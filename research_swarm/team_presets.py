"""Team presets: catalog objects that expand to a roster.v2 and a full request.

Sibling of panel-template.v1. Presets are data pinned by content_sha256, never
host-executed instructions. Shipped snapshots live under catalogs/team-presets/.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .archive import canonical_json, sha256_bytes

TEAM_PRESET_SCHEMA = "team-preset.v1"
SHIPPED_PRESETS_RELATIVE = Path("catalogs") / "team-presets"
_EVERYDAY_DECISION_USE_WHEN = (
    "Use when the owner is deciding a purchase or payment and can give a budget, "
    "a place, hard constraints, and an as-of date."
)
_USE_WHEN_BY_PRESET_ID = {
    "everyday-decision": _EVERYDAY_DECISION_USE_WHEN,
}
_GENERIC_USE_WHEN = (
    "Use when the question matches this preset; call get_preset for its owner inputs."
)
_SHA256_LEN = 64
_OWNER_INPUT_KEYS = ("key", "prompt", "required", "per_case_instruction")
_MEMBER_REQUIRED = (
    "member_id",
    "profile_id",
    "profile_version",
    "profile_content_sha256",
    "capability",
    "mission",
    "focus",
    "starter_queries",
)
_PRESET_REQUIRED = (
    "schema_version",
    "preset_id",
    "version",
    "content_sha256",
    "topology",
    "members",
    "non_substitutability_reason",
    "request_skeleton",
    "owner_inputs",
    "language",
)


class TeamPresetError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def default_team_presets_root(repo_root: str | Path | None = None) -> Path:
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[1]
    return Path(repo_root).expanduser().resolve() / SHIPPED_PRESETS_RELATIVE


def preset_use_when(preset: Mapping[str, Any]) -> str:
    """One line a client can read without opening the roster.

    Explicit ``use_when`` on the document wins. Shipped presets that do not
    carry the field keep their content hash and take the line from here.
    """

    explicit = preset.get("use_when")
    if isinstance(explicit, str) and explicit.strip():
        return " ".join(explicit.split())
    return _USE_WHEN_BY_PRESET_ID.get(str(preset.get("preset_id") or ""), _GENERIC_USE_WHEN)


def preset_content_sha256(value: Mapping[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("content_sha256", None)
    return sha256_bytes(canonical_json(unsigned))


def _require_str(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TeamPresetError("INVALID_PRESET", f"{field} must be a non-empty string")
    return value


def _require_sha256(value: Any, *, field: str) -> str:
    text = _require_str(value, field=field)
    if len(text) != _SHA256_LEN or any(ch not in "0123456789abcdef" for ch in text):
        raise TeamPresetError("INVALID_PRESET", f"{field} must be a lowercase sha256 hex digest")
    return text


def validate_team_preset(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TeamPresetError("INVALID_PRESET", "team preset must be an object")
    missing = [name for name in _PRESET_REQUIRED if name not in value]
    if missing:
        raise TeamPresetError("INVALID_PRESET", f"team preset missing {missing}")
    if value["schema_version"] != TEAM_PRESET_SCHEMA:
        raise TeamPresetError("INVALID_PRESET", "schema_version must be team-preset.v1")
    _require_str(value["preset_id"], field="preset_id")
    _require_str(value["version"], field="version")
    _require_str(value["language"], field="language")
    _require_str(value["non_substitutability_reason"], field="non_substitutability_reason")
    if value["topology"] not in {"PANEL"}:
        raise TeamPresetError("INVALID_PRESET", "preset topology must be PANEL")
    members = value["members"]
    if not isinstance(members, list) or len(members) < 2:
        raise TeamPresetError("INVALID_PRESET", "preset members must have at least two entries")
    seen_ids: set[str] = set()
    for index, member in enumerate(members):
        if not isinstance(member, Mapping):
            raise TeamPresetError("INVALID_PRESET", f"members[{index}] must be an object")
        missing_member = [name for name in _MEMBER_REQUIRED if name not in member]
        if missing_member:
            raise TeamPresetError(
                "INVALID_PRESET",
                f"members[{index}] missing {missing_member}",
            )
        member_id = _require_str(member["member_id"], field=f"members[{index}].member_id")
        if member_id in seen_ids:
            raise TeamPresetError("INVALID_PRESET", f"duplicate member_id: {member_id}")
        seen_ids.add(member_id)
        _require_str(member["profile_id"], field=f"members[{index}].profile_id")
        _require_str(member["profile_version"], field=f"members[{index}].profile_version")
        _require_sha256(
            member["profile_content_sha256"],
            field=f"members[{index}].profile_content_sha256",
        )
        _require_str(member["capability"], field=f"members[{index}].capability")
        _require_str(member["mission"], field=f"members[{index}].mission")
        _require_str(member["focus"], field=f"members[{index}].focus")
        queries = member["starter_queries"]
        if not isinstance(queries, list) or not queries or not all(
            isinstance(item, str) and item.strip() for item in queries
        ):
            raise TeamPresetError(
                "INVALID_PRESET",
                f"members[{index}].starter_queries must be a non-empty string list",
            )
    skeleton = value["request_skeleton"]
    if not isinstance(skeleton, Mapping):
        raise TeamPresetError("INVALID_PRESET", "request_skeleton must be an object")
    _require_str(skeleton.get("deliverable"), field="request_skeleton.deliverable")
    constraints = skeleton.get("constraints")
    if not isinstance(constraints, list) or not all(isinstance(item, str) for item in constraints):
        raise TeamPresetError("INVALID_PRESET", "request_skeleton.constraints must be a string list")
    budget = skeleton.get("usage_budget")
    if not isinstance(budget, Mapping) or not isinstance(budget.get("max_total_tokens"), int):
        raise TeamPresetError(
            "INVALID_PRESET",
            "request_skeleton.usage_budget.max_total_tokens must be an integer",
        )
    owner_inputs = value["owner_inputs"]
    if not isinstance(owner_inputs, list):
        raise TeamPresetError("INVALID_PRESET", "owner_inputs must be a list")
    seen_keys: set[str] = set()
    for index, item in enumerate(owner_inputs):
        if not isinstance(item, Mapping):
            raise TeamPresetError("INVALID_PRESET", f"owner_inputs[{index}] must be an object")
        missing_input = [name for name in _OWNER_INPUT_KEYS if name not in item]
        if missing_input:
            raise TeamPresetError(
                "INVALID_PRESET",
                f"owner_inputs[{index}] missing {missing_input}",
            )
        key = _require_str(item["key"], field=f"owner_inputs[{index}].key")
        if key in seen_keys:
            raise TeamPresetError("INVALID_PRESET", f"duplicate owner_inputs key: {key}")
        seen_keys.add(key)
        _require_str(item["prompt"], field=f"owner_inputs[{index}].prompt")
        if not isinstance(item["required"], bool):
            raise TeamPresetError("INVALID_PRESET", f"owner_inputs[{index}].required must be a boolean")
        _require_str(
            item["per_case_instruction"],
            field=f"owner_inputs[{index}].per_case_instruction",
        )
    digest = preset_content_sha256(value)
    if value["content_sha256"] != digest:
        raise TeamPresetError("INVALID_PRESET", "preset content_sha256 mismatch")
    return json.loads(canonical_json(value).decode("utf-8"))


def load_shipped_presets(root: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    base = default_team_presets_root() if root is None else Path(root)
    presets: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    if not base.is_dir():
        return [], []
    for path in sorted(base.glob("*/preset.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            dropped.append({"id": path.parent.name, "reason": str(exc)})
            continue
        try:
            presets.append(validate_team_preset(raw))
        except TeamPresetError as exc:
            identity = path.parent.name
            if isinstance(raw, dict) and raw.get("preset_id"):
                identity = str(raw["preset_id"])
            dropped.append({"id": identity, "reason": exc.message})
    return presets, dropped


def load_shipped_profiles(preset_id: str, root: Path | None = None) -> list[dict[str, Any]]:
    base = default_team_presets_root() if root is None else Path(root)
    directory = base / preset_id / "profiles"
    if not directory.is_dir():
        return []
    snapshots: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            snapshots.append(payload)
    return snapshots


def compact_question(question: str, *, limit: int = 180) -> str:
    compact = " ".join(str(question).split())
    if not compact or len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


_STARTER_TOKEN = re.compile(r"\{(question|owner:([A-Za-z_][A-Za-z0-9_]*))\}")


def resolve_starter_placeholders(
    queries: list[str],
    *,
    question: str,
    owner_inputs: Mapping[str, str] | None = None,
) -> list[str]:
    """Replace ``{question}`` and ``{owner:key}`` before a query can be searched.

    A query that still names a missing owner input is dropped. Literal queries
    with no placeholder are kept, so a domain preset can still ship its own seeds.
    """

    short = compact_question(question)
    supplied = {
        str(key): " ".join(str(value).split())
        for key, value in dict(owner_inputs or {}).items()
        if str(value).strip()
    }
    resolved: list[str] = []
    for raw in queries:
        text = str(raw).strip()
        if not text:
            continue
        if "{" not in text and "}" not in text:
            resolved.append(text)
            continue
        missing = False

        def replace(match: re.Match[str]) -> str:
            nonlocal missing
            if match.group(1) == "question":
                if not short:
                    missing = True
                    return ""
                return short
            value = supplied.get(match.group(2) or "", "")
            if not value:
                missing = True
                return ""
            return value

        replaced = _STARTER_TOKEN.sub(replace, text)
        if missing or "{" in replaced or "}" in replaced:
            continue
        replaced = " ".join(replaced.split())
        if replaced:
            resolved.append(replaced)
    return resolved


def question_starter_queries(question: str, *, market_seeds: bool = True) -> list[str]:
    """Derive per-run search seeds from the question so generic lenses actually search.

    Market seeds stay on for everyday-decision. Other presets must not be
    steered into shop and price queries.
    """

    short = compact_question(question)
    if not short:
        return []
    if not market_seeds:
        return [
            short,
            f"{short} official documentation primary source",
            f"{short} dated report changelog",
            f"{short} maintainer or user report",
        ]
    return [
        short,
        f"{short} live price shop URL observation date",
        f"{short} independent test review",
        f"{short} official rules compatibility datasheet",
        f"{short} currently sold availability cheaper alternative",
        f"{short} recent user reports complaints discontinued",
    ]


def merge_starter_queries(
    preset_queries: list[str],
    question: str,
    *,
    market_seeds: bool = True,
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in list(preset_queries) + question_starter_queries(
        question, market_seeds=market_seeds
    ):
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(text)
    return merged


def parse_owner_input_flags(values: list[str] | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in values or []:
        key, separator, value = item.partition("=")
        if not separator or not key.strip():
            raise TeamPresetError(
                "INVALID_OWNER_INPUT",
                "--owner-input must use key=value",
            )
        parsed[key.strip()] = value
    return parsed


def apply_owner_inputs(
    *,
    skeleton_constraints: list[str],
    owner_input_specs: list[Mapping[str, Any]],
    owner_inputs: Mapping[str, str] | None,
    existing_owner_context: list[Mapping[str, str]] | None,
    per_case: bool,
) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Merge supplied owner answers into owner_context; optionally add per-case constraints."""

    supplied = {str(key): str(value) for key, value in dict(owner_inputs or {}).items()}
    context = [dict(row) for row in existing_owner_context or [] if isinstance(row, Mapping)]
    constraints = list(skeleton_constraints)
    missing: list[str] = []
    for spec in owner_input_specs:
        key = str(spec["key"])
        if key in supplied and str(supplied[key]).strip():
            context.append(
                {
                    "provenance": "owner_stated",
                    "statement": f"{key}: {supplied[key].strip()}",
                }
            )
            continue
        if spec.get("required"):
            missing.append(key)
            if per_case:
                instruction = str(spec["per_case_instruction"]).strip()
                constraints.append(
                    f"Owner input '{key}' is missing. {instruction}"
                )
    return constraints, context, missing
