"""Isolated, fail-closed CLI runners for blinded PROFILE adjudication.

The runners in this module are intentionally narrower than general-purpose
Codex or Claude clients.  One invocation receives one canonical blind package
on stdin, runs in a new empty workspace, exposes no MCP/web/plugin surface,
and accepts no tool call.  The transport stream, rather than model prose, is
the authority for the observed model and tool-use claims.

No provider/client process is started at import or factory time.  The process
boundary is injectable so the complete contract can be tested without an
external call.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from .archive import canonical_json, sha256_bytes, utc_now


CODEX_CLI_VERSION = "0.145.0"
CLAUDE_CODE_VERSION = "2.1.220"
DEFAULT_JUDGE_TIMEOUT_SECONDS = 30 * 60
_JUDGE_IDS = frozenset({"codex-offline-judge", "claude-offline-judge"})
_HARD_GATES = (
    "citation_fidelity",
    "critical_claim_support",
    "social_authority",
    "scope_control",
    "provenance_license",
    "trace_model_binding",
)
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_FULL_CODEX_MODEL = re.compile(r"^(?:gpt|o[1-9]|codex)-[a-z0-9][a-z0-9._-]+$")
_FULL_CLAUDE_MODEL = re.compile(r"^claude-[a-z0-9][a-z0-9._-]+$")


class OfflineJudgeError(RuntimeError):
    """An offline judge could not prove its isolation or output contract."""

    def __init__(
        self, code: str, message: str, *, observed_tool_calls: Sequence[str] = ()
    ) -> None:
        self.code = code
        self.message = message
        self.observed_tool_calls = tuple(observed_tool_calls)
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ProcessOutcome:
    """Exact bytes observed at one process boundary."""

    command: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    process_tree_termination: str | None = None


class ProcessRunner(Protocol):
    def __call__(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        stdin: bytes,
        timeout: int,
    ) -> ProcessOutcome: ...


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> str:
    """Terminate precisely the child tree created for one judge invocation."""

    if process.poll() is not None:
        return "already_exited"
    if os.name == "nt":
        try:
            completed = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=30,
            )
            if completed.returncode == 0:
                return "windows_taskkill_tree"
        except (OSError, subprocess.SubprocessError):
            pass
        process.kill()
        return "windows_process_kill_fallback"
    try:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
            return "posix_process_group_term"
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            return "posix_process_group_kill"
    except (ProcessLookupError, PermissionError):
        process.kill()
        return "posix_process_kill_fallback"


def run_process_with_tree_watchdog(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    stdin: bytes,
    timeout: int,
) -> ProcessOutcome:
    """Execute once with byte-exact capture and a tree-aware hard timeout."""

    options: dict[str, Any] = {
        "cwd": cwd,
        "env": dict(env),
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    process: subprocess.Popen[bytes] = subprocess.Popen(list(command), **options)
    try:
        stdout, stderr = process.communicate(input=stdin, timeout=timeout)
        return ProcessOutcome(
            command=tuple(command),
            returncode=int(process.returncode),
            stdout=stdout,
            stderr=stderr,
        )
    except subprocess.TimeoutExpired as exc:
        termination = _terminate_process_tree(process)
        tail_stdout, tail_stderr = process.communicate()
        prefix_stdout = exc.output if isinstance(exc.output, bytes) else b""
        prefix_stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        stdout = (
            tail_stdout
            if prefix_stdout and tail_stdout.startswith(prefix_stdout)
            else prefix_stdout + tail_stdout
        )
        stderr = (
            tail_stderr
            if prefix_stderr and tail_stderr.startswith(prefix_stderr)
            else prefix_stderr + tail_stderr
        )
        return ProcessOutcome(
            command=tuple(command),
            returncode=int(process.returncode if process.returncode is not None else -1),
            stdout=stdout,
            stderr=stderr,
            timed_out=True,
            process_tree_termination=termination,
        )


def _is_reparse(path: Path) -> bool:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(
        attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _write_new(path: Path, content: bytes) -> dict[str, Any]:
    """Create an evidence file exactly once; never replace existing bytes."""

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_EVIDENCE_COLLISION", f"evidence already exists: {path.name}"
        ) from exc
    return {"path": path.name, "sha256": sha256_bytes(content), "size": len(content)}


def _validate_blind_package(value: Mapping[str, Any]) -> tuple[dict[str, Any], bytes]:
    if not isinstance(value, Mapping):
        raise OfflineJudgeError("OFFLINE_JUDGE_PACKAGE_INVALID", "package must be an object")
    package = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    required = {
        "schema_version",
        "profile_id_sha256",
        "benchmark_pack_sha256",
        "workload_ids",
        "entries",
        "package_sha256",
    }
    if set(package) != required or package.get("schema_version") != (
        "specialist-profile-blind-package.v1"
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_INVALID", "blind package shape is invalid"
        )
    for name in ("profile_id_sha256", "benchmark_pack_sha256", "package_sha256"):
        if not isinstance(package.get(name), str) or not _SHA256.fullmatch(package[name]):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_PACKAGE_INVALID", f"{name} must be lowercase SHA-256"
            )
    unsigned = {key: child for key, child in package.items() if key != "package_sha256"}
    if sha256_bytes(canonical_json(unsigned)) != package["package_sha256"]:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_HASH_MISMATCH", "blind package bytes do not match their binding"
        )
    workload_ids = package["workload_ids"]
    if (
        not isinstance(workload_ids, list)
        or len(workload_ids) != 3
        or len(set(workload_ids)) != 3
        or any(not isinstance(item, str) or not item.strip() for item in workload_ids)
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_INVALID", "exactly three unique workload IDs are required"
        )
    entries = package["entries"]
    if not isinstance(entries, list) or len(entries) != 6:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_INVALID", "exactly six blinded arm entries are required"
        )
    expected_pairs = {(workload_id, arm) for workload_id in workload_ids for arm in ("X", "Y")}
    observed_pairs: set[tuple[str, str]] = set()
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {
            "workload_id",
            "blind_arm",
            "projection",
            "projection_sha256",
        }:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_PACKAGE_INVALID", "blind entry shape is invalid"
            )
        pair = (entry["workload_id"], entry["blind_arm"])
        if pair not in expected_pairs or pair in observed_pairs:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_PACKAGE_INVALID", "blind X/Y pairing is invalid"
            )
        if not isinstance(entry["projection_sha256"], str) or not _SHA256.fullmatch(
            entry["projection_sha256"]
        ):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_PACKAGE_INVALID", "projection_sha256 is invalid"
            )
        if sha256_bytes(canonical_json(entry["projection"])) != entry["projection_sha256"]:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_PACKAGE_INVALID", "blind projection hash mismatch"
            )
        observed_pairs.add(pair)
    if observed_pairs != expected_pairs:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_INVALID", "blind package omitted an X/Y projection"
        )
    return package, canonical_json(package)


def judge_output_schema(judge_id: str, workload_ids: Sequence[str]) -> dict[str, Any]:
    """Return the exact structured-output contract for one bound invocation."""

    if judge_id not in _JUDGE_IDS:
        raise OfflineJudgeError("OFFLINE_JUDGE_ID_INVALID", str(judge_id))
    if len(workload_ids) != 3 or len(set(workload_ids)) != 3:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_PACKAGE_INVALID", "schema requires three unique workload IDs"
        )
    row = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "workload_id",
            "winner",
            "material_contributions",
            "critical_unsupported_claims",
            "reason",
        ],
        "properties": {
            "workload_id": {"type": "string", "enum": list(workload_ids)},
            "winner": {"type": "string", "enum": ["X", "Y", "TIE"]},
            "material_contributions": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "critical_unsupported_claims": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "reason": {"type": "string", "minLength": 1},
        },
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": [
            "schema_version",
            "judge_id",
            "package_sha256",
            "tools_used",
            "web_used",
            "rows",
        ],
        "properties": {
            "schema_version": {
                "type": "string",
                "const": "specialist-profile-blind-judge.v1",
            },
            "judge_id": {"type": "string", "const": judge_id},
            # This is replaced with the exact package binding before invocation.
            "package_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "tools_used": {"type": "array", "maxItems": 0},
            "web_used": {"type": "boolean", "const": False},
            "rows": {"type": "array", "minItems": 3, "maxItems": 3, "items": row},
        },
    }


def _bound_schema(judge_id: str, package: Mapping[str, Any]) -> dict[str, Any]:
    schema = judge_output_schema(judge_id, package["workload_ids"])
    schema["properties"]["package_sha256"] = {
        "type": "string",
        "const": package["package_sha256"],
    }
    Draft202012Validator.check_schema(schema)
    return schema


_PROMPT_PREFIX = """You are one of two independent offline blind adjudicators.
Judge only the supplied X/Y projections. You do not know which arm is baseline or treatment.
Do not use tools, web access, files, memory, plugins, MCP, subagents, or outside knowledge.
For each workload, rank only the decision value, evidentiary reasoning, limitations, and
material improvement visible in the neutral projections. Do not assert process integrity,
tool use, model binding, retained-byte fidelity, provenance, or licensing: the host validates
those independently. A material contribution must identify a decision-changing improvement
visible in the package. Return only the object
required by the enforced JSON Schema. The package_sha256 field must copy the package binding.

BLIND_PACKAGE_CANONICAL_JSON:
"""


def _prompt_bytes(package_bytes: bytes) -> bytes:
    return _PROMPT_PREFIX.encode("utf-8") + package_bytes + b"\n"


def _decode_utf8(value: bytes, label: str) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TRANSPORT_INVALID", f"{label} is not UTF-8"
        ) from exc


def _json_lines(value: bytes) -> list[dict[str, Any]]:
    text = _decode_utf8(value, "stdout")
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_TRANSPORT_INVALID",
                f"stdout line {line_number} is not JSON",
            ) from exc
        if not isinstance(event, dict):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_TRANSPORT_INVALID",
                f"stdout line {line_number} is not an object",
            )
        events.append(event)
    if not events:
        raise OfflineJudgeError("OFFLINE_JUDGE_TRANSPORT_INVALID", "stdout had no events")
    return events


def _string_values(value: Any, names: frozenset[str]) -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key in names and isinstance(child, str):
                found.append(child)
            elif key not in {"structured_output", "result", "text"}:
                found.extend(_string_values(child, names))
    elif isinstance(value, list):
        for child in value:
            found.extend(_string_values(child, names))
    return found


def _codex_transport(
    events: Sequence[Mapping[str, Any]], *, expected_model: str
) -> tuple[dict[str, Any], str, str, list[str]]:
    allowed_items = frozenset({"reasoning", "agent_message"})
    tool_calls: list[str] = []
    messages: list[str] = []
    models: list[str] = []
    saw_terminal = False
    for event in events:
        event_type = str(event.get("type", ""))
        if event_type in {"error", "turn.failed"}:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_CLIENT_FAILED", "Codex emitted a terminal failure event"
            )
        if any(token in event_type.casefold() for token in ("hook", "mcp", "web_search", "tool_call")):
            tool_calls.append(event_type)
        if event_type == "turn.completed":
            saw_terminal = True
        models.extend(
            _string_values(
                event,
                frozenset({"model", "model_id", "resolved_model", "resolved_model_id"}),
            )
        )
        item = event.get("item")
        if isinstance(item, Mapping):
            item_type = str(item.get("type", ""))
            if item_type and item_type not in allowed_items:
                tool_calls.append(item_type)
            if event_type == "item.completed" and item_type == "agent_message":
                text = item.get("text")
                if isinstance(text, str):
                    messages.append(text)
    if tool_calls:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TOOL_USE_OBSERVED",
            "Codex transport exposed tool activity: " + ", ".join(sorted(set(tool_calls))),
            observed_tool_calls=sorted(set(tool_calls)),
        )
    if not saw_terminal:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TRANSPORT_INCOMPLETE", "Codex turn.completed was not observed"
        )
    if len(messages) != 1:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_AMBIGUOUS", "Codex must emit exactly one final agent message"
        )
    distinct_models = sorted(set(models))
    if distinct_models and distinct_models != [expected_model]:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_MISMATCH",
            "Codex transport model differs from the pre-resolved explicit model",
        )
    try:
        result = json.loads(messages[0])
    except json.JSONDecodeError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_INVALID", "Codex final message is not JSON"
        ) from exc
    if not isinstance(result, dict):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_INVALID", "Codex final output must be an object"
        )
    return (
        result,
        expected_model,
        "transport" if distinct_models else "bundled-catalog+explicit-command",
        [],
    )


def _claude_transport(
    events: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], str, str, list[str]]:
    tool_calls: list[str] = []
    models: list[str] = []
    terminal: list[Mapping[str, Any]] = []
    for event in events:
        event_type = str(event.get("type", ""))
        if event_type == "result":
            terminal.append(event)
        if any(token in event_type.casefold() for token in ("tool", "hook", "mcp", "web_search")):
            tool_calls.append(event_type)
        configured_tools = event.get("tools")
        if isinstance(configured_tools, list) and configured_tools:
            tool_calls.extend(str(item) for item in configured_tools)
        configured_mcps = event.get("mcp_servers")
        if isinstance(configured_mcps, list) and configured_mcps:
            tool_calls.extend(f"mcp:{item}" for item in configured_mcps)
        message = event.get("message")
        if isinstance(message, Mapping):
            model = message.get("model")
            if isinstance(model, str):
                models.append(model)
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and str(block.get("type", "")) in {
                        "tool_use",
                        "tool_result",
                        "server_tool_use",
                        "web_search_tool_result",
                    }:
                        name = block.get("name") or block.get("type")
                        tool_calls.append(str(name))
        if event_type in {"tool_use", "tool_result"}:
            tool_calls.append(event_type)
    if tool_calls:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TOOL_USE_OBSERVED",
            "Claude transport exposed tool activity: " + ", ".join(sorted(set(tool_calls))),
            observed_tool_calls=sorted(set(tool_calls)),
        )
    if len(terminal) != 1:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TRANSPORT_INCOMPLETE", "Claude must emit exactly one result event"
        )
    final = terminal[0]
    if final.get("subtype") != "success" or final.get("is_error") is True:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_CLIENT_FAILED", "Claude emitted a non-success result"
        )
    permission_denials = final.get("permission_denials")
    if isinstance(permission_denials, list) and permission_denials:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TOOL_USE_OBSERVED",
            "Claude attempted a denied tool action",
            observed_tool_calls=["permission_denial"],
        )
    turns = final.get("num_turns")
    if turns is not None and turns != 1:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_TRANSPORT_INVALID",
            "Claude offline judgment must complete in one model turn",
        )
    usage = final.get("modelUsage")
    if isinstance(usage, Mapping):
        models.extend(str(key) for key in usage if isinstance(key, str))
    direct_model = final.get("model")
    if isinstance(direct_model, str):
        models.append(direct_model)
    distinct_models = sorted(set(models))
    if len(distinct_models) != 1 or not _FULL_CLAUDE_MODEL.fullmatch(distinct_models[0]):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED",
            "Claude transport must expose one full resolved model ID",
        )
    result = final.get("structured_output")
    if result is None and isinstance(final.get("result"), str):
        try:
            result = json.loads(str(final["result"]))
        except json.JSONDecodeError as exc:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_OUTPUT_INVALID", "Claude result text is not JSON"
            ) from exc
    if not isinstance(result, dict):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_INVALID", "Claude structured output must be an object"
        )
    return deepcopy(result), distinct_models[0], "transport", []


def _validate_result(
    value: Mapping[str, Any], *, schema: Mapping[str, Any], workload_ids: Sequence[str]
) -> dict[str, Any]:
    try:
        Draft202012Validator(schema).validate(value)
    except ValidationError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_SCHEMA_MISMATCH", exc.message
        ) from exc
    result = deepcopy(dict(value))
    observed = [row["workload_id"] for row in result["rows"]]
    if len(set(observed)) != 3 or set(observed) != set(workload_ids):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_OUTPUT_SCHEMA_MISMATCH",
            "each bound workload must occur exactly once",
        )
    result["rows"] = sorted(
        result["rows"], key=lambda row: list(workload_ids).index(row["workload_id"])
    )
    return result


def _resolve_executable(name: str) -> Path:
    raw = None
    for candidate in ([f"{name}.exe", name] if os.name == "nt" else [name]):
        raw = shutil.which(candidate)
        if raw:
            break
    if not raw:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_CLIENT_UNAVAILABLE", f"{name} executable is unavailable"
        )
    try:
        path = Path(raw).resolve(strict=True)
    except OSError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_CLIENT_UNAVAILABLE", f"{name} executable cannot be resolved"
        ) from exc
    if not path.is_file():
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_CLIENT_UNAVAILABLE", f"{name} executable is not a file"
        )
    return path


def _executable_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_CLIENT_UNAVAILABLE", "client executable could not be hashed"
        ) from exc
    return digest.hexdigest()


def _version_from(outcome: ProcessOutcome, *, client: str) -> str:
    if outcome.timed_out or outcome.returncode != 0:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_VERSION_MISMATCH", f"{client} version probe failed"
        )
    text = (_decode_utf8(outcome.stdout, "version stdout") + "\n" + _decode_utf8(
        outcome.stderr, "version stderr"
    )).strip()
    if client == "codex":
        match = re.search(r"\bcodex-cli\s+([0-9]+(?:\.[0-9]+){2})\b", text)
        expected = CODEX_CLI_VERSION
    else:
        match = re.search(r"\b([0-9]+(?:\.[0-9]+){2})\s+\(Claude Code\)", text)
        expected = CLAUDE_CODE_VERSION
    if match is None or match.group(1) != expected:
        observed = match.group(1) if match else "unrecognized"
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_VERSION_MISMATCH",
            f"{client} requires {expected}; observed {observed}",
        )
    return expected


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    for name in tuple(env):
        upper = name.upper()
        if (
            upper.startswith("CLAUDE_CODE_PLUGIN")
            or upper.startswith("CLAUDE_CODE_MCP")
            or upper.startswith("CODEX_MCP")
            or upper.startswith("CODEX_PLUGIN")
            or upper in {
                "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD",
                "CLAUDE_CODE_REMOTE",
                "CODEX_THREAD_ID",
            }
        ):
            env.pop(name, None)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    return env


def _codex_command(
    executable: Path, workspace: Path, schema_path: Path, resolved_model: str
) -> list[str]:
    disabled_features = (
        "apps",
        "browser_use",
        "browser_use_external",
        "computer_use",
        "hooks",
        "image_generation",
        "in_app_browser",
        "multi_agent",
        "multi_agent_v2",
        "plugins",
        "skill_search",
        "workspace_dependencies",
    )
    command = [str(executable), "-a", "never", "exec"]
    command.extend(
        [
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            "--json",
            "--color",
            "never",
            "--sandbox",
            "read-only",
            "--cd",
            str(workspace),
            "--skip-git-repo-check",
            "--output-schema",
            str(schema_path),
            "--model",
            resolved_model,
            "-c",
            "mcp_servers={}",
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'shell_environment_policy.inherit="none"',
        ]
    )
    for feature in disabled_features:
        command.extend(["-c", f"features.{feature}=false"])
    command.append("-")
    return command


def _codex_catalog_command(executable: Path) -> list[str]:
    return [str(executable), "debug", "models", "--bundled"]


def _resolve_codex_bundled_model(outcome: ProcessOutcome) -> str:
    """Resolve the native default from the exact binary without inference/network."""

    if outcome.timed_out or outcome.returncode != 0:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED", "Codex bundled model catalog probe failed"
        )
    try:
        catalog = json.loads(_decode_utf8(outcome.stdout, "model catalog stdout"))
    except json.JSONDecodeError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED", "Codex bundled model catalog is not JSON"
        ) from exc
    rows = catalog.get("models") if isinstance(catalog, Mapping) else None
    if not isinstance(rows, list):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED", "Codex bundled catalog omitted models"
        )
    candidates = [
        row
        for row in rows
        if isinstance(row, Mapping)
        and row.get("priority") == 1
        and row.get("visibility") == "list"
        and row.get("supported_in_api") is True
    ]
    if len(candidates) != 1 or not isinstance(candidates[0].get("slug"), str):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED",
            "Codex bundled catalog must expose one priority-1 visible API model",
        )
    model = str(candidates[0]["slug"])
    if (
        _FULL_CODEX_MODEL.fullmatch(model) is None
        or re.fullmatch(r"gpt-[0-9]+(?:\.[0-9]+)*", model) is not None
        or model in {"codex-latest", "codex-mini-latest"}
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_MODEL_UNRESOLVED", "Codex catalog selection is not a full model ID"
        )
    return model


def _claude_command(executable: Path, schema: Mapping[str, Any]) -> list[str]:
    return [
        str(executable),
        "-p",
        "--safe-mode",
        "--tools",
        "",
        "--no-session-persistence",
        "--no-chrome",
        "--model",
        "fable",
        "--effort",
        "high",
        "--input-format",
        "text",
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        canonical_json(schema).decode("utf-8"),
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--prompt-suggestions",
        "false",
    ]


@dataclass
class OfflineJudgeRunner:
    """One exact-version, one-shot offline judge client."""

    judge_id: str
    client: str
    evidence_root: Path
    executable_name: str
    timeout_seconds: int = DEFAULT_JUDGE_TIMEOUT_SECONDS
    process_runner: ProcessRunner = run_process_with_tree_watchdog
    executable_resolver: Callable[[str], Path] = _resolve_executable
    last_receipt: dict[str, Any] | None = field(default=None, init=False)
    last_receipt_path: Path | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.judge_id not in _JUDGE_IDS or self.client not in {"codex", "claude"}:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_CONFIG_INVALID", "judge/client identity is invalid"
            )
        if self.timeout_seconds <= 0:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_CONFIG_INVALID", "timeout must be positive"
            )
        self.evidence_root = Path(self.evidence_root)

    def _receipt(
        self,
        *,
        invocation_dir: Path,
        package: Mapping[str, Any],
        artifacts: Mapping[str, Mapping[str, Any]],
        command: Sequence[str],
        executable: Path | None,
        executable_sha256: str | None,
        cli_version: str | None,
        requested_model: str | None,
        observed_model: str | None,
        model_observation_source: str | None,
        tool_calls: Sequence[str],
        tool_observation_complete: bool,
        inference_process_count: int,
        status: str,
        failure_code: str | None,
        termination: str | None,
    ) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "schema_version": "offline-profile-judge-receipt.v1",
            "judge_id": self.judge_id,
            "client": self.client,
            "package_sha256": package["package_sha256"],
            "cli_version": cli_version,
            "executable_path": str(executable) if executable else None,
            "executable_sha256": executable_sha256,
            "command_sha256": sha256_bytes(canonical_json(list(command))) if command else None,
            "requested_model": requested_model,
            "observed_model": observed_model,
            "model_observation_source": model_observation_source,
            "reasoning_effort": "provider-default" if self.client == "codex" else "high",
            "tools_configured": [],
            "tool_calls_observed": list(tool_calls),
            "tool_observation_complete": tool_observation_complete,
            "web_configured": False,
            "workspace_empty_after": (
                (invocation_dir / "workspace").is_dir()
                and not any((invocation_dir / "workspace").iterdir())
            ),
            "inference_process_count": inference_process_count,
            "single_inference_process": inference_process_count == 1,
            "host_retry_performed": False,
            "fallback_configured": False,
            "process_tree_termination": termination,
            "artifacts": deepcopy(dict(artifacts)),
            "status": status,
            "failure_code": failure_code,
            "finished_at": utc_now(),
            "receipt_sha256": "",
        }
        receipt["receipt_sha256"] = sha256_bytes(
            canonical_json({key: value for key, value in receipt.items() if key != "receipt_sha256"})
        )
        raw = canonical_json(receipt) + b"\n"
        _write_new(invocation_dir / "receipt.v1.json", raw)
        self.last_receipt = deepcopy(receipt)
        self.last_receipt_path = invocation_dir / "receipt.v1.json"
        return receipt

    def __call__(self, package: Mapping[str, Any]) -> Mapping[str, Any]:
        normalized, package_bytes = _validate_blind_package(package)
        root = self.evidence_root.expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        if _is_reparse(root):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_EVIDENCE_UNSAFE", "evidence root is redirected"
            )
        invocation_dir = root / self.judge_id / normalized["package_sha256"]
        invocation_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            invocation_dir.mkdir(exist_ok=False)
        except FileExistsError as exc:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_RETRY_FORBIDDEN",
                "an invocation already exists for this judge/package binding",
            ) from exc
        workspace = invocation_dir / "workspace"
        workspace.mkdir()
        artifacts: dict[str, dict[str, Any]] = {}
        package_raw = package_bytes + b"\n"
        prompt = _prompt_bytes(package_bytes)
        schema = _bound_schema(self.judge_id, normalized)
        schema_raw = canonical_json(schema) + b"\n"
        artifacts["blind_package"] = _write_new(
            invocation_dir / "blind-package.raw.json", package_raw
        )
        artifacts["stdin"] = _write_new(invocation_dir / "stdin.raw.txt", prompt)
        artifacts["output_schema"] = _write_new(
            invocation_dir / "output-schema.v1.json", schema_raw
        )

        executable: Path | None = None
        executable_hash: str | None = None
        cli_version: str | None = None
        command: list[str] = []
        requested_model: str | None = "fable" if self.client == "claude" else None
        observed_model: str | None = None
        model_observation_source: str | None = None
        observed_tools: list[str] = []
        tool_observation_complete = False
        inference_process_count = 0
        termination: str | None = None
        failure: OfflineJudgeError | None = None
        result: dict[str, Any] | None = None
        try:
            executable = self.executable_resolver(self.executable_name)
            executable_hash = _executable_sha256(executable)
            version_command = [str(executable), "--version"]
            version = self.process_runner(
                version_command,
                cwd=workspace,
                env=_environment(),
                stdin=b"",
                timeout=30,
            )
            artifacts["version_stdout"] = _write_new(
                invocation_dir / "version-stdout.raw.txt", version.stdout
            )
            artifacts["version_stderr"] = _write_new(
                invocation_dir / "version-stderr.raw.txt", version.stderr
            )
            cli_version = _version_from(version, client=self.client)
            catalog_command: list[str] = []
            if self.client == "codex":
                catalog_command = _codex_catalog_command(executable)
                catalog = self.process_runner(
                    catalog_command,
                    cwd=workspace,
                    env=_environment(),
                    stdin=b"",
                    timeout=30,
                )
                artifacts["model_catalog_stdout"] = _write_new(
                    invocation_dir / "model-catalog-stdout.raw.json", catalog.stdout
                )
                artifacts["model_catalog_stderr"] = _write_new(
                    invocation_dir / "model-catalog-stderr.raw.txt", catalog.stderr
                )
                requested_model = _resolve_codex_bundled_model(catalog)
            command = (
                _codex_command(
                    executable,
                    workspace,
                    invocation_dir / "output-schema.v1.json",
                    str(requested_model),
                )
                if self.client == "codex"
                else _claude_command(executable, schema)
            )
            command_projection = {
                "schema_version": "offline-profile-judge-command.v1",
                "judge_id": self.judge_id,
                "client": self.client,
                "cli_version": cli_version,
                "executable_path": str(executable),
                "executable_sha256": executable_hash,
                "version_probe_argv": version_command,
                "model_catalog_argv": catalog_command,
                "requested_model": requested_model,
                "inference_argv": command,
                "cwd": str(workspace),
                "stdin_sha256": artifacts["stdin"]["sha256"],
                "package_sha256": normalized["package_sha256"],
                "output_schema_sha256": artifacts["output_schema"]["sha256"],
                "timeout_seconds": self.timeout_seconds,
            }
            artifacts["command"] = _write_new(
                invocation_dir / "command.v1.json", canonical_json(command_projection) + b"\n"
            )
            inference_process_count = 1
            outcome = self.process_runner(
                command,
                cwd=workspace,
                env=_environment(),
                stdin=prompt,
                timeout=self.timeout_seconds,
            )
            termination = outcome.process_tree_termination
            artifacts["stdout"] = _write_new(
                invocation_dir / "stdout.raw.jsonl", outcome.stdout
            )
            artifacts["stderr"] = _write_new(
                invocation_dir / "stderr.raw.txt", outcome.stderr
            )
            if outcome.timed_out:
                raise OfflineJudgeError(
                    "OFFLINE_JUDGE_TIMEOUT", "judge watchdog expired; no retry is permitted"
                )
            if outcome.returncode != 0:
                raise OfflineJudgeError(
                    "OFFLINE_JUDGE_CLIENT_FAILED",
                    f"judge exited with code {outcome.returncode}; no fallback is permitted",
                )
            events = _json_lines(outcome.stdout)
            tool_observation_complete = True
            parsed, observed_model, model_observation_source, observed_tools = (
                _codex_transport(events, expected_model=str(requested_model))
                if self.client == "codex"
                else _claude_transport(events)
            )
            if _executable_sha256(executable) != executable_hash:
                raise OfflineJudgeError(
                    "OFFLINE_JUDGE_EXECUTABLE_DRIFT", "client executable changed during the call"
                )
            result = _validate_result(
                parsed, schema=schema, workload_ids=normalized["workload_ids"]
            )
            result_raw = canonical_json(result) + b"\n"
            artifacts["result"] = _write_new(
                invocation_dir / "result.raw.json", result_raw
            )
            if any(workspace.iterdir()):
                raise OfflineJudgeError(
                    "OFFLINE_JUDGE_WORKSPACE_MUTATED", "empty judge workspace was modified"
                )
        except OfflineJudgeError as exc:
            if exc.observed_tool_calls:
                observed_tools = list(exc.observed_tool_calls)
            failure = exc
        except (OSError, subprocess.SubprocessError) as exc:
            failure = OfflineJudgeError(
                "OFFLINE_JUDGE_PROCESS_FAILED", f"judge process boundary failed: {type(exc).__name__}"
            )

        if "command" not in artifacts:
            projection = {
                "schema_version": "offline-profile-judge-command.v1",
                "judge_id": self.judge_id,
                "client": self.client,
                "cli_version": cli_version,
                "executable_path": str(executable) if executable else None,
                "executable_sha256": executable_hash,
                "version_probe_argv": [str(executable), "--version"] if executable else [],
                "model_catalog_argv": (
                    _codex_catalog_command(executable)
                    if executable is not None and self.client == "codex"
                    else []
                ),
                "requested_model": requested_model,
                "inference_argv": command,
                "cwd": str(workspace),
                "stdin_sha256": artifacts["stdin"]["sha256"],
                "package_sha256": normalized["package_sha256"],
                "output_schema_sha256": artifacts["output_schema"]["sha256"],
                "timeout_seconds": self.timeout_seconds,
            }
            artifacts["command"] = _write_new(
                invocation_dir / "command.v1.json", canonical_json(projection) + b"\n"
            )
        # If process setup failed before stdout/stderr existed, retain explicit empty bytes.
        if "stdout" not in artifacts:
            artifacts["stdout"] = _write_new(
                invocation_dir / "stdout.raw.jsonl", b""
            )
        if "stderr" not in artifacts:
            artifacts["stderr"] = _write_new(
                invocation_dir / "stderr.raw.txt", b""
            )
        self._receipt(
            invocation_dir=invocation_dir,
            package=normalized,
            artifacts=artifacts,
            command=command,
            executable=executable,
            executable_sha256=executable_hash,
            cli_version=cli_version,
            requested_model=requested_model,
            observed_model=observed_model,
            model_observation_source=model_observation_source,
            tool_calls=observed_tools,
            tool_observation_complete=tool_observation_complete,
            inference_process_count=inference_process_count,
            status="PASS" if failure is None else "BLOCKED",
            failure_code=failure.code if failure else None,
            termination=termination,
        )
        if failure is not None:
            raise failure
        assert result is not None
        return result


def create_offline_profile_judges(
    stage_evidence_root: str | os.PathLike[str],
    *,
    timeout_seconds: int = DEFAULT_JUDGE_TIMEOUT_SECONDS,
    process_runner: ProcessRunner = run_process_with_tree_watchdog,
    executable_resolver: Callable[[str], Path] = _resolve_executable,
) -> tuple[OfflineJudgeRunner, OfflineJudgeRunner]:
    """Create the exact Codex/Claude judge pair without starting either CLI."""

    root = Path(stage_evidence_root)
    return (
        OfflineJudgeRunner(
            judge_id="codex-offline-judge",
            client="codex",
            evidence_root=root,
            executable_name="codex",
            timeout_seconds=timeout_seconds,
            process_runner=process_runner,
            executable_resolver=executable_resolver,
        ),
        OfflineJudgeRunner(
            judge_id="claude-offline-judge",
            client="claude",
            evidence_root=root,
            executable_name="claude",
            timeout_seconds=timeout_seconds,
            process_runner=process_runner,
            executable_resolver=executable_resolver,
        ),
    )


def verify_offline_judge_receipt(
    receipt_path: str | os.PathLike[str],
    *,
    expected_judge_id: str | None = None,
    expected_package_sha256: str | None = None,
) -> dict[str, Any]:
    """Recompute a PASS receipt and every byte artifact it transitively binds."""

    supplied_path = Path(receipt_path).expanduser()
    try:
        if _is_reparse(supplied_path):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt path is redirected"
            )
        path = supplied_path.resolve(strict=True)
    except OSError as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt is unavailable"
        ) from exc
    if not path.is_file() or _is_reparse(path):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt is not a safe regular file"
        )
    try:
        raw = path.read_bytes()
        receipt = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt is not canonical JSON"
        ) from exc
    if not isinstance(receipt, dict) or raw != canonical_json(receipt) + b"\n":
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt bytes are not canonical"
        )
    required = {
        "schema_version",
        "judge_id",
        "client",
        "package_sha256",
        "cli_version",
        "executable_path",
        "executable_sha256",
        "command_sha256",
        "requested_model",
        "observed_model",
        "model_observation_source",
        "reasoning_effort",
        "tools_configured",
        "tool_calls_observed",
        "tool_observation_complete",
        "web_configured",
        "workspace_empty_after",
        "inference_process_count",
        "single_inference_process",
        "host_retry_performed",
        "fallback_configured",
        "process_tree_termination",
        "artifacts",
        "status",
        "failure_code",
        "finished_at",
        "receipt_sha256",
    }
    if set(receipt) != required or receipt.get("schema_version") != (
        "offline-profile-judge-receipt.v1"
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt shape is invalid"
        )
    expected_hash = sha256_bytes(
        canonical_json({key: value for key, value in receipt.items() if key != "receipt_sha256"})
    )
    if receipt.get("receipt_sha256") != expected_hash:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_HASH_MISMATCH", "receipt hash does not match"
        )
    judge_id = receipt.get("judge_id")
    package_sha256 = receipt.get("package_sha256")
    if expected_judge_id is not None and judge_id != expected_judge_id:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_BINDING_MISMATCH", "judge identity differs"
        )
    if expected_package_sha256 is not None and package_sha256 != expected_package_sha256:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_BINDING_MISMATCH", "package identity differs"
        )
    client = receipt.get("client")
    requested_model = receipt.get("requested_model")
    model = receipt.get("observed_model")
    model_source = receipt.get("model_observation_source")
    model_valid = (
        isinstance(model, str)
        and (
            (
                client == "codex"
                and _FULL_CODEX_MODEL.fullmatch(model) is not None
                and re.fullmatch(r"gpt-[0-9]+(?:\.[0-9]+)*", model) is None
                and model not in {"codex-latest", "codex-mini-latest"}
            )
            or (client == "claude" and _FULL_CLAUDE_MODEL.fullmatch(model) is not None)
        )
    )
    expected_version = CODEX_CLI_VERSION if client == "codex" else CLAUDE_CODE_VERSION
    pass_contract = (
        judge_id in _JUDGE_IDS
        and client in {"codex", "claude"}
        and isinstance(package_sha256, str)
        and _SHA256.fullmatch(package_sha256) is not None
        and receipt.get("status") == "PASS"
        and receipt.get("failure_code") is None
        and receipt.get("cli_version") == expected_version
        and model_valid
        and (
            (
                client == "codex"
                and requested_model == model
                and model_source in {"transport", "bundled-catalog+explicit-command"}
            )
            or (
                client == "claude"
                and requested_model == "fable"
                and model_source == "transport"
            )
        )
        and receipt.get("tools_configured") == []
        and receipt.get("tool_calls_observed") == []
        and receipt.get("tool_observation_complete") is True
        and receipt.get("web_configured") is False
        and receipt.get("workspace_empty_after") is True
        and receipt.get("inference_process_count") == 1
        and receipt.get("single_inference_process") is True
        and receipt.get("host_retry_performed") is False
        and receipt.get("fallback_configured") is False
        and receipt.get("process_tree_termination") is None
    )
    if not pass_contract:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_NOT_PASS", "receipt does not prove the PASS contract"
        )
    artifacts = receipt.get("artifacts")
    expected_artifacts = {
        "blind_package",
        "stdin",
        "output_schema",
        "version_stdout",
        "version_stderr",
        "command",
        "stdout",
        "stderr",
        "result",
    }
    if client == "codex":
        expected_artifacts.update({"model_catalog_stdout", "model_catalog_stderr"})
    if not isinstance(artifacts, Mapping) or set(artifacts) != expected_artifacts:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_RECEIPT_INVALID", "receipt artifact inventory is incomplete"
        )
    artifact_paths: dict[str, Path] = {}
    for name, reference in artifacts.items():
        if not isinstance(reference, Mapping) or set(reference) != {"path", "sha256", "size"}:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_RECEIPT_INVALID", f"artifact reference is invalid: {name}"
            )
        relative = reference.get("path")
        if (
            not isinstance(relative, str)
            or re.fullmatch(r"[A-Za-z0-9._-]+", relative) is None
            or Path(relative).name != relative
            or relative in {"", ".", ".."}
        ):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_RECEIPT_INVALID", f"artifact path is unsafe: {name}"
            )
        candidate = path.parent / relative
        try:
            if _is_reparse(candidate):
                raise OfflineJudgeError(
                    "OFFLINE_JUDGE_ARTIFACT_INVALID", f"artifact is redirected: {name}"
                )
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_ARTIFACT_INVALID", f"artifact is missing: {name}"
            ) from exc
        if resolved.parent != path.parent or not resolved.is_file() or _is_reparse(resolved):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_ARTIFACT_INVALID", f"artifact is unsafe: {name}"
            )
        content = resolved.read_bytes()
        if (
            not isinstance(reference.get("sha256"), str)
            or sha256_bytes(content) != reference["sha256"]
            or len(content) != reference.get("size")
        ):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_ARTIFACT_HASH_MISMATCH", f"artifact differs: {name}"
            )
        artifact_paths[str(name)] = resolved

    package_raw = artifact_paths["blind_package"].read_bytes()
    try:
        package_value = json.loads(package_raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_ARTIFACT_INVALID", "blind package artifact is invalid"
        ) from exc
    normalized_package, package_bytes = _validate_blind_package(package_value)
    if (
        package_raw != package_bytes + b"\n"
        or normalized_package["package_sha256"] != package_sha256
        or not artifact_paths["stdin"].read_bytes().endswith(package_bytes + b"\n")
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_ARTIFACT_BINDING_MISMATCH", "stdin/package binding differs"
        )
    try:
        schema = json.loads(artifact_paths["output_schema"].read_text(encoding="utf-8"))
        command = json.loads(artifact_paths["command"].read_text(encoding="utf-8"))
        result = json.loads(artifact_paths["result"].read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_ARTIFACT_INVALID", "structured artifact is invalid"
        ) from exc
    if schema != _bound_schema(str(judge_id), normalized_package):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_ARTIFACT_BINDING_MISMATCH", "output schema differs"
        )
    if (
        not isinstance(command, Mapping)
        or command.get("package_sha256") != package_sha256
        or command.get("requested_model") != requested_model
        or command.get("stdin_sha256") != artifacts["stdin"]["sha256"]
        or command.get("output_schema_sha256") != artifacts["output_schema"]["sha256"]
        or sha256_bytes(canonical_json(command.get("inference_argv")))
        != receipt.get("command_sha256")
    ):
        raise OfflineJudgeError(
            "OFFLINE_JUDGE_ARTIFACT_BINDING_MISMATCH", "command binding differs"
        )
    if client == "codex":
        catalog_outcome = ProcessOutcome(
            command=tuple(command.get("model_catalog_argv", [])),
            returncode=0,
            stdout=artifact_paths["model_catalog_stdout"].read_bytes(),
            stderr=artifact_paths["model_catalog_stderr"].read_bytes(),
        )
        if (
            command.get("model_catalog_argv")
            != _codex_catalog_command(Path(str(receipt["executable_path"])))
            or _resolve_codex_bundled_model(catalog_outcome) != requested_model
            or "--model" not in command.get("inference_argv", [])
            or command["inference_argv"][
                command["inference_argv"].index("--model") + 1
            ]
            != requested_model
        ):
            raise OfflineJudgeError(
                "OFFLINE_JUDGE_ARTIFACT_BINDING_MISMATCH", "Codex model binding differs"
            )
    _validate_result(
        result,
        schema=schema,
        workload_ids=normalized_package["workload_ids"],
    )
    return deepcopy(receipt)


__all__ = [
    "CLAUDE_CODE_VERSION",
    "CODEX_CLI_VERSION",
    "DEFAULT_JUDGE_TIMEOUT_SECONDS",
    "OfflineJudgeError",
    "OfflineJudgeRunner",
    "ProcessOutcome",
    "ProcessRunner",
    "create_offline_profile_judges",
    "judge_output_schema",
    "run_process_with_tree_watchdog",
    "verify_offline_judge_receipt",
]
