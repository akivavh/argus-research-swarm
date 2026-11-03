"""Roster templates: role mix and budgets from a sealed run, without its topic.

A template keeps capability, tools, and budgets. It does not keep mission,
focus, queries, domain, or profile ids from the source run. Those fields are
topic text. Start fills them from the caller's topic slots.

Default width is the full source roster. The offline measurement on the five
reference runs (2026-10-14) found primary-page claims per member flat from the
first seats to the last, so trimming the tail drops decision value, not only
volume. A start may pass a smaller width; the capability mix is then the
largest-remainder share of the source mix.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from .archive import RunArchive, canonical_json, sha256_bytes
from .models import Capability, specialist_profile_content_sha256

TEMPLATE_SCHEMA = "roster-template.v1"
TEMPLATES_DIRNAME = "roster-templates"
# Near-full delivery. The five reference runs are all at or above 36/39.
DELIVERY_RATIO_MILLI = 900
REFUSED_STATES = frozenset({"BLOCKED", "FAILED", "CANCELLED"})
_TOOL_TOKEN_MAX = 40
_DEFAULT_TOOLS = ("WebSearch", "WebFetch")

_METHOD_STEPS: dict[str, tuple[str, ...]] = {
    "DISCOVERY": (
        "Search for sources that can settle the topic.",
        "Keep a lead only when it names a page to open.",
        "Stop when further search repeats the same pages.",
    ),
    "SOURCE_TRACE": (
        "Open the primary page for the topic.",
        "Record what that page states and what it does not.",
        "Separate a lead from a page that was retrieved.",
    ),
    "PRIMARY_DOC_ANALYSIS": (
        "Read the primary document for the topic.",
        "Quote or locate the passage that carries the claim.",
        "Name the gap when the document does not settle it.",
    ),
    "SCIENTIFIC_METHOD": (
        "Identify the design and the measured outcome.",
        "Check whether the sample and the estimand match the topic.",
        "Do not pool results that are not comparable.",
    ),
    "QUANTITATIVE_ANALYSIS": (
        "Extract the figure, the unit, and the population.",
        "Keep uncertainty next to the point estimate.",
        "Refuse a comparison when the units differ.",
    ),
    "DOMAIN_ADJUDICATION": (
        "Apply the stated rule to the topic.",
        "Prefer the primary rule over a paraphrase.",
        "Leave the question open when the rule does not reach it.",
    ),
    "ADVERSARIAL_CHECK": (
        "Look for a source that contradicts the leading claim.",
        "Prefer a primary page over a restatement.",
        "Keep the contradiction even when it is inconvenient.",
    ),
}


class TemplateError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def delivery_meets_threshold(declared: int, merged: int) -> bool:
    if declared < 1 or merged < 0 or merged > declared:
        return False
    return merged * 1000 >= declared * DELIVERY_RATIO_MILLI


def assert_template_source(
    *,
    state: str,
    declared: int,
    merged: int,
    seal_matched: bool,
) -> None:
    """Refuse anything that is not a sealed COMPLETED run with near-full delivery."""

    normalized = str(state or "").strip().upper()
    if normalized in REFUSED_STATES or normalized != "COMPLETED":
        raise TemplateError(
            "TEMPLATE_STATE_REFUSED",
            f"template save accepts a COMPLETED run, not {normalized or 'empty'}",
        )
    if not seal_matched:
        raise TemplateError(
            "TEMPLATE_SEAL_UNVERIFIED",
            "template save requires a MATCHED seal digest",
        )
    if not delivery_meets_threshold(declared, merged):
        raise TemplateError(
            "TEMPLATE_DELIVERY_BELOW_THRESHOLD",
            f"roster delivery {merged}/{declared} is below "
            f"{DELIVERY_RATIO_MILLI / 1000:.2f}",
        )


def template_content_sha256(value: Mapping[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("content_sha256", None)
    return sha256_bytes(canonical_json(unsigned))


def select_slot_indexes(slots: list[Mapping[str, Any]], width: int) -> list[int]:
    """Largest-remainder share of the capability mix, in template order.

    Ties on the fractional part go to the capability that appears first.
    """

    count = len(slots)
    if width < 1 or width > count:
        raise TemplateError(
            "TEMPLATE_WIDTH",
            f"width must be from 1 to {count}",
        )
    if width == count:
        return list(range(count))
    groups: dict[str, list[int]] = defaultdict(list)
    order: list[str] = []
    for index, slot in enumerate(slots):
        capability = str(slot.get("capability") or "")
        if capability not in groups:
            order.append(capability)
        groups[capability].append(index)
    quotas = {name: len(groups[name]) * width / count for name in order}
    floors = {name: int(quotas[name]) for name in order}
    remaining = width - sum(floors.values())
    ranked = sorted(
        order,
        key=lambda name: (-(quotas[name] - floors[name]), order.index(name)),
    )
    for name in ranked:
        if remaining <= 0:
            break
        floors[name] += 1
        remaining -= 1
    chosen: list[int] = []
    for name in order:
        chosen.extend(groups[name][: floors[name]])
    chosen.sort()
    return chosen


def render_profile(
    *,
    template_id: str,
    slot: Mapping[str, Any],
    topic: str,
    defaults_version: int = 2,
    resolved_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a topic-specific profile from capability and tools only."""

    capability = str(slot["capability"])
    try:
        Capability(capability)
    except ValueError as exc:
        raise TemplateError(
            "TEMPLATE_CAPABILITY",
            f"slot {slot.get('slot_id')} capability is not routable",
        ) from exc
    text = topic.strip()
    if not text:
        raise TemplateError("TEMPLATE_TOPIC_SLOTS", "a topic slot must be non-empty")
    slot_id = str(slot["slot_id"])
    steps = _METHOD_STEPS[capability]
    if type(defaults_version) is not int or defaults_version not in {1, 2}:
        raise TemplateError("TEMPLATE_INVALID", "unknown profile_defaults_version")
    if defaults_version == 1:
        tools = [str(item) for item in slot.get("required_tools") or _DEFAULT_TOOLS]
    else:
        from .search_plan import member_plan
        plan = resolved_plan if resolved_plan is not None else member_plan({"search_plan": {}})
        if plan.get("effective") not in {None, "x_first", "parallel", "web_first"}:
            raise TemplateError("TEMPLATE_SEARCH_PLAN", "unknown resolved search plan")
        defaults = (["XSearch", *_DEFAULT_TOOLS] if plan.get("effective") in {"x_first", "parallel"}
                    else list(_DEFAULT_TOOLS))
        allowed = plan.get("allowed_native_tools", defaults)
        tools = ([str(item) for item in slot["required_tools"]] if "required_tools" in slot
                 else [name for name in defaults if name in allowed])
    topic_digest = sha256_bytes(text.encode("utf-8"))[:12]
    identity = ("" if defaults_version == 1 else "-m" + sha256_bytes(canonical_json({
        "capability": capability, "required_tools": tools, "defaults_version": defaults_version,
        "template_id": template_id, "slot_id": slot_id, "topic": text,
    })))
    snapshot: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": f"tpl-{_safe_id(template_id)}-{slot_id}-{topic_digest}{identity}",
        "version": "1.0.0" if defaults_version == 1 else "1.1.0",
        "content_sha256": "",
        "domain": text[:180],
        "capability": capability,
        "mission": f"Apply {capability} to this topic: {text}",
        "verifiable_deliverables": [f"Sourced findings on: {text}"],
        "method_checklist": [step for step in steps],
        "source_hierarchy": ["Retrieved primary page", "Named lead"],
        "limits": ["Do not treat an unopened lead as proof."],
        "contraindications": ["The topic is outside this capability."],
        "stop_rules": ["No new primary page remains to open."],
        "required_tools": tools,
        "required_inputs": [text],
        "output_schema": {"type": "object", "required": ["findings"]},
        "provenance": {
            "origin": "clean-room local profile",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": None,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {},
            "known_failures": [],
            "decision_reason": "Generated from a roster template capability and the caller topic.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    snapshot["content_sha256"] = specialist_profile_content_sha256(snapshot)
    return snapshot


def _safe_id(value: str) -> str:
    cleaned = "".join(char if char.isalnum() else "-" for char in value)
    return cleaned.strip("-") or "template"


def build_template_document(
    *,
    run_id: str,
    seal_sha256: str,
    roster: Mapping[str, Any],
    request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    profiles_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Assemble a topic-free template. Caller has already checked state and seal."""

    delivery = receipt.get("roster_delivery")
    if not isinstance(delivery, Mapping):
        raise TemplateError(
            "TEMPLATE_RECEIPT_MISSING",
            "sealed receipt has no roster_delivery",
        )
    try:
        declared = int(delivery["declared"])
        merged = int(delivery["merged"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TemplateError(
            "TEMPLATE_RECEIPT_MISSING",
            "roster_delivery declared and merged must be integers",
        ) from exc
    members = roster.get("members")
    if not isinstance(members, list) or not members:
        raise TemplateError("TEMPLATE_ROSTER_MISSING", "roster has no members")
    slots: list[dict[str, Any]] = []
    policy = request.get("tool_policy") if isinstance(request.get("tool_policy"), Mapping) else None
    member_to_slot: dict[str, str] = {}
    for index, member in enumerate(members, start=1):
        if not isinstance(member, Mapping):
            raise TemplateError("TEMPLATE_ROSTER_MISSING", "roster member is not an object")
        profile_id = str(member.get("profile_id") or "")
        profile = profiles_by_id.get(profile_id)
        if profile is None:
            raise TemplateError(
                "TEMPLATE_PROFILE_MISSING",
                f"sealed profile for member {index} is not in the archive",
            )
        expected_hash = str(member.get("profile_content_sha256") or "")
        actual_hash = str(profile.get("content_sha256") or "")
        if expected_hash and actual_hash and expected_hash != actual_hash:
            raise TemplateError(
                "TEMPLATE_PROFILE_HASH_MISMATCH",
                f"profile hash mismatch at member {index}",
            )
        capability = str(profile.get("capability") or "")
        try:
            Capability(capability)
        except ValueError as exc:
            raise TemplateError(
                "TEMPLATE_CAPABILITY",
                f"member {index} capability is not routable",
            ) from exc
        tools = _tools_of(profile)
        slot_id = f"slot-{index:02d}"
        member_id = str(member.get("member_id") or "")
        if member_id:
            member_to_slot[member_id] = slot_id
        slots.append(
            {
                "slot_id": slot_id,
                "capability": capability,
                "required_tools": tools,
            }
        )
    usage = request.get("usage_budget") if isinstance(request.get("usage_budget"), Mapping) else None
    if not isinstance(usage, Mapping) or not isinstance(usage.get("max_total_tokens"), int):
        raise TemplateError(
            "TEMPLATE_BUDGET_MISSING",
            "source request has no usage_budget.max_total_tokens",
        )
    receipt_usage = (
        receipt.get("usage_budget") if isinstance(receipt.get("usage_budget"), Mapping) else {}
    )
    branch = request.get("branch_budget")
    if not isinstance(branch, Mapping):
        branch = {"max_per_lens": 0, "max_total": 0, "max_waves": 0}
    context = request.get("context_budget")
    if not isinstance(context, Mapping):
        context = {"warn_threshold": 0.25}
    document: dict[str, Any] = {
        "schema_version": TEMPLATE_SCHEMA,
        "template_id": f"rt-{run_id}",
        "version": "1",
        "profile_defaults_version": 2,
        "source": {
            "run_id": run_id,
            "seal_sha256": seal_sha256,
            "state": "COMPLETED",
            "declared": declared,
            "merged": merged,
            "tokens_ceiling": int(usage["max_total_tokens"]),
            "tokens_actual": _optional_int(receipt_usage.get("actual")),
            "tokens_estimate": _optional_int(receipt_usage.get("estimate")),
        },
        "default_width": len(slots),
        "width_basis": "full_roster_primary_page_claims_flat",
        "topology": str(roster.get("topology") or "PANEL"),
        "usage_budget": {
            "max_total_tokens": int(usage["max_total_tokens"]),
            "acknowledge_over_estimate": bool(usage.get("acknowledge_over_estimate", False)),
            "ceiling_source": str(usage.get("ceiling_source") or "explicit"),
        },
        "branch_budget": {
            "max_per_lens": _budget_axis(branch, "max_per_lens"),
            "max_total": _budget_axis(branch, "max_total"),
            "max_waves": _budget_axis(branch, "max_waves"),
        },
        "context_budget": {
            "warn_threshold": context.get("warn_threshold", 0.25),
        },
        "slots": slots,
    }
    remapped = _remap_tool_policy(policy, member_to_slot)
    if remapped is not None:
        document["tool_policy"] = remapped
    if "search_plan" in request:
        from .search_plan import normalize_search_plan
        plan = normalize_search_plan(request["search_plan"])
        unknown = set(plan["members"]) - set(member_to_slot)
        if unknown:
            raise TemplateError("TEMPLATE_SEARCH_PLAN", f"unknown source member IDs: {sorted(unknown)}")
        document["search_plan"] = {"default": plan["default"], "members": {
            member_to_slot[member_id]: mode for member_id, mode in plan["members"].items()}}
    document["content_sha256"] = template_content_sha256(document)
    return document


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _budget_axis(budget: Mapping[str, Any], key: str) -> int:
    raw = budget.get(key, 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise TemplateError(
            "TEMPLATE_BUDGET_MISSING",
            f"branch_budget.{key} must be a non-negative integer",
        )
    return raw


def _tools_of(profile: Mapping[str, Any]) -> list[str]:
    raw = profile.get("required_tools")
    if not isinstance(raw, list):
        return list(_DEFAULT_TOOLS)
    tools: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise TemplateError("TEMPLATE_TOOLS", "required_tools must be strings")
        text = item.strip()
        if len(text) > _TOOL_TOKEN_MAX or any(char.isspace() for char in text):
            raise TemplateError(
                "TEMPLATE_TOOLS",
                "required_tools must be short tool names, not topic prose",
            )
        tools.append(text)
    return tools


def _remap_tool_policy(
    policy: Mapping[str, Any] | None,
    member_to_slot: Mapping[str, str],
) -> dict[str, Any] | None:
    if not isinstance(policy, Mapping) or not policy:
        return None
    remapped: dict[str, Any] = {}
    for key in ("allow", "deny"):
        if key in policy:
            remapped[key] = list(policy[key]) if isinstance(policy[key], list) else policy[key]
    members = policy.get("members")
    if isinstance(members, Mapping):
        moved: dict[str, Any] = {}
        for member_id, layer in members.items():
            slot_id = member_to_slot.get(str(member_id))
            if slot_id is None:
                raise TemplateError(
                    "TEMPLATE_TOOL_POLICY",
                    "tool_policy.members names a member that is not on the roster",
                )
            moved[slot_id] = dict(layer) if isinstance(layer, Mapping) else layer
        remapped["members"] = moved
    return remapped or None


def load_profiles(run_dir: Path) -> dict[str, dict[str, Any]]:
    folder = run_dir / "profiles"
    found: dict[str, dict[str, Any]] = {}
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("schema_version") != "specialist-profile-snapshot.v1":
            continue
        profile_id = payload.get("profile_id")
        if isinstance(profile_id, str) and profile_id:
            found[profile_id] = payload
    return found


def templates_root(archive_root: Path) -> Path:
    return archive_root / TEMPLATES_DIRNAME


def write_template(archive_root: Path, document: Mapping[str, Any]) -> dict[str, Any]:
    """Store a template. The same semantic body returns the existing version."""

    template_id = str(document.get("template_id") or "")
    if not template_id:
        raise TemplateError("TEMPLATE_INVALID", "template_id is required")
    directory = templates_root(archive_root) / template_id
    directory.mkdir(parents=True, exist_ok=True)
    existing = _read_versions(directory)
    proposed = dict(document)
    for item in existing:
        if _semantic(item) == _semantic(proposed):
            return item
    version = str(len(existing) + 1)
    proposed["version"] = version
    proposed["content_sha256"] = template_content_sha256(proposed)
    path = directory / f"{version}.json"
    path.write_bytes(canonical_json(proposed) + b"\n")
    return json.loads(canonical_json(proposed))


def read_template(
    archive_root: Path,
    template_id: str,
    version: str | None = None,
) -> dict[str, Any]:
    directory = templates_root(archive_root) / template_id
    existing = _read_versions(directory)
    if not existing:
        raise TemplateError("TEMPLATE_NOT_FOUND", f"no template {template_id}")
    if version is None:
        return existing[-1]
    for item in existing:
        if str(item.get("version")) == version:
            return item
    raise TemplateError(
        "TEMPLATE_NOT_FOUND",
        f"no template {template_id}@{version}",
    )


def list_templates(archive_root: Path) -> list[dict[str, Any]]:
    root = templates_root(archive_root)
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        try:
            item = read_template(archive_root, directory.name)
        except TemplateError:
            continue
        source = item.get("source") if isinstance(item.get("source"), Mapping) else {}
        mix: dict[str, int] = defaultdict(int)
        for slot in item.get("slots") or []:
            if isinstance(slot, Mapping):
                mix[str(slot.get("capability") or "")] += 1
        rows.append(
            {
                "template_id": item["template_id"],
                "version": item["version"],
                "content_sha256": item["content_sha256"],
                "default_width": item["default_width"],
                "source_run_id": source.get("run_id"),
                "declared": source.get("declared"),
                "merged": source.get("merged"),
                "capability_counts": dict(mix),
            }
        )
    return rows


def read_catalog_seal_row(archive_root: Path, run_id: str) -> tuple[str, str | None]:
    """Read state and seal digest from a copy, so the source catalog is untouched.

    Opening a WAL catalog in place creates ``-wal`` and ``-shm`` beside it.
    The copy is the read.
    """

    import shutil
    import tempfile

    database = archive_root / "catalog.sqlite"
    if not database.is_file():
        raise TemplateError(
            "TEMPLATE_SOURCE_UNREADABLE",
            "source root has no catalog.sqlite",
        )
    temporary = Path(tempfile.mkdtemp(prefix="roster-template-catalog-"))
    try:
        try:
            shutil.copy2(database, temporary / "catalog.sqlite")
            for suffix in ("-wal", "-shm"):
                sidecar = database.with_name(database.name + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, temporary / f"catalog.sqlite{suffix}")
        except OSError as exc:
            raise TemplateError(
                "TEMPLATE_SOURCE_UNREADABLE",
                f"source catalog could not be copied: {exc}",
            ) from exc
        try:
            connection = sqlite3.connect(temporary / "catalog.sqlite", timeout=5)
        except sqlite3.Error as exc:
            raise TemplateError(
                "TEMPLATE_SOURCE_UNREADABLE",
                f"source catalog could not be opened: {exc}",
            ) from exc
        try:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT state, seal_sha256 FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise TemplateError(
                "TEMPLATE_SOURCE_UNREADABLE",
                f"source catalog could not be read: {exc}",
            ) from exc
        finally:
            connection.close()
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    if row is None:
        raise TemplateError("TEMPLATE_NOT_FOUND", f"run {run_id} is not in the source catalog")
    seal = row["seal_sha256"]
    return str(row["state"] or ""), seal if isinstance(seal, str) and seal else None


def verified_seal_digest(archive: RunArchive, recorded: str | None) -> str:
    verified = archive.verify()
    if not verified.valid or not verified.seal_sha256:
        raise TemplateError(
            "TEMPLATE_SEAL_UNVERIFIED",
            "archive seal does not verify",
        )
    if not recorded or verified.seal_sha256 != recorded:
        raise TemplateError(
            "TEMPLATE_SEAL_UNVERIFIED",
            "archive seal digest does not match the catalog digest",
        )
    return verified.seal_sha256


def _semantic(document: Mapping[str, Any]) -> str:
    body = dict(document)
    body.pop("content_sha256", None)
    body.pop("version", None)
    return sha256_bytes(canonical_json(body))


def _read_versions(directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir():
        return []
    rows: list[tuple[int, dict[str, Any]]] = []
    for path in directory.glob("*.json"):
        if not path.stem.isdigit():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise TemplateError("TEMPLATE_INVALID", f"{path.name} is unreadable") from exc
        if not isinstance(payload, dict):
            raise TemplateError("TEMPLATE_INVALID", f"{path.name} is not an object")
        digest = template_content_sha256(payload)
        if payload.get("content_sha256") != digest:
            raise TemplateError("TEMPLATE_INVALID", f"{path.name} content_sha256 mismatch")
        rows.append((int(path.stem), payload))
    rows.sort(key=lambda item: item[0])
    return [item for _, item in rows]


def _read_json_object(path: Path, code: str, message: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TemplateError(code, message) from exc
    if not isinstance(payload, dict):
        raise TemplateError(code, message)
    return payload


def assemble_template_from_run_dir(
    *,
    run_id: str,
    run_dir: Path,
    state: str,
    seal_sha256: str,
    seal_matched: bool,
) -> dict[str, Any]:
    """Build a template from a run directory the caller has already authorized."""

    if str(state).strip().upper() != "COMPLETED" or not seal_matched:
        assert_template_source(
            state=state, declared=1, merged=1, seal_matched=seal_matched
        )
    request = _read_json_object(
        run_dir / "request.v1.json",
        "TEMPLATE_SOURCE_UNREADABLE",
        "source request is unreadable",
    )
    roster = _read_json_object(
        run_dir / "roster.v1.json",
        "TEMPLATE_ROSTER_MISSING",
        "source roster is missing",
    )
    receipt = _read_json_object(
        run_dir / "final" / "run-receipt.v1.json",
        "TEMPLATE_RECEIPT_MISSING",
        "source receipt is missing",
    )
    delivery = receipt.get("roster_delivery")
    if not isinstance(delivery, Mapping):
        raise TemplateError("TEMPLATE_RECEIPT_MISSING", "sealed receipt has no roster_delivery")
    try:
        declared = int(delivery["declared"])
        merged = int(delivery["merged"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TemplateError(
            "TEMPLATE_RECEIPT_MISSING",
            "roster_delivery declared and merged must be integers",
        ) from exc
    assert_template_source(
        state=state, declared=declared, merged=merged, seal_matched=True
    )
    return build_template_document(
        run_id=run_id,
        seal_sha256=seal_sha256,
        roster=roster,
        request=request,
        receipt=receipt,
        profiles_by_id=load_profiles(run_dir),
    )


def _applied_tool_policy(
    document: Mapping[str, Any], slot_ids: set[str]
) -> dict[str, Any] | None:
    policy = document.get("tool_policy")
    if not isinstance(policy, Mapping) or not policy:
        return None
    applied: dict[str, Any] = {}
    for key in ("allow", "deny"):
        if key in policy:
            applied[key] = list(policy[key]) if isinstance(policy[key], list) else policy[key]
    members = policy.get("members")
    if isinstance(members, Mapping):
        kept = {
            str(member_id): dict(layer) if isinstance(layer, Mapping) else layer
            for member_id, layer in members.items()
            if str(member_id) in slot_ids
        }
        if kept:
            applied["members"] = kept
    return applied or None


def _same_policy(left: Mapping[str, Any] | None, right: Mapping[str, Any] | None) -> bool:
    return canonical_json(left or {}) == canonical_json(right or {})


def plan_template_start(
    document: Mapping[str, Any],
    *,
    question: str | None,
    topic_slots: Sequence[str] | None,
    width: int | None,
    usage_budget: Mapping[str, Any] | None,
    branch_budget: Mapping[str, Any] | None,
    context_budget: Mapping[str, Any] | None,
    tool_policy: Mapping[str, Any] | None,
    search_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Choose seats and topic text for a start. The caller stores the profiles."""

    slots = document.get("slots")
    if not isinstance(slots, list) or not slots:
        raise TemplateError("TEMPLATE_INVALID", "template has no slots")
    if width is None:
        selected = document.get("default_width")
        if isinstance(selected, bool) or not isinstance(selected, int):
            selected = len(slots)
    elif isinstance(width, bool) or not isinstance(width, int):
        raise TemplateError("TEMPLATE_WIDTH", "width must be an integer")
    else:
        selected = width
    indexes = select_slot_indexes(list(slots), selected)
    chosen = [slots[index] for index in indexes]
    text = str(question or "").strip()
    if topic_slots is None:
        if not text:
            raise TemplateError(
                "TEMPLATE_TOPIC_SLOTS",
                "a question or one topic slot per seat is required",
            )
        topics = [
            f"{text} — {slot['capability']} {slot['slot_id']}" for slot in chosen
        ]
    else:
        if isinstance(topic_slots, (str, bytes)) or not isinstance(topic_slots, Sequence):
            raise TemplateError("TEMPLATE_TOPIC_SLOTS", "topic_slots must be a list of strings")
        topics = [str(item).strip() for item in topic_slots]
        if len(topics) != len(chosen) or any(not item for item in topics):
            raise TemplateError(
                "TEMPLATE_TOPIC_SLOTS",
                f"topic_slots must contain {len(chosen)} non-empty strings",
            )
        if not text:
            text = topics[0]
    template_usage = document.get("usage_budget")
    if not isinstance(template_usage, Mapping) or not isinstance(
        template_usage.get("max_total_tokens"), int
    ):
        raise TemplateError("TEMPLATE_BUDGET_MISSING", "template has no usage ceiling")
    template_ceiling = int(template_usage["max_total_tokens"])
    if usage_budget is None:
        applied_usage = {
            "max_total_tokens": template_ceiling,
            "acknowledge_over_estimate": bool(
                template_usage.get("acknowledge_over_estimate", False)
            ),
            "ceiling_source": str(template_usage.get("ceiling_source") or "explicit"),
        }
    else:
        if not isinstance(usage_budget, Mapping):
            raise TemplateError("TEMPLATE_BUDGET", "usage_budget must be an object")
        raw_ceiling = usage_budget.get("max_total_tokens")
        if isinstance(raw_ceiling, bool) or not isinstance(raw_ceiling, int) or raw_ceiling < 1:
            raise TemplateError(
                "TEMPLATE_BUDGET",
                "usage_budget.max_total_tokens must be a positive integer",
            )
        if raw_ceiling > template_ceiling:
            raise TemplateError(
                "TEMPLATE_BUDGET",
                f"usage ceiling {raw_ceiling} exceeds the template ceiling {template_ceiling}",
            )
        ack = usage_budget.get(
            "acknowledge_over_estimate",
            template_usage.get("acknowledge_over_estimate", False),
        )
        if not isinstance(ack, bool):
            raise TemplateError(
                "TEMPLATE_BUDGET",
                "usage_budget.acknowledge_over_estimate must be a boolean",
            )
        applied_usage = {
            "max_total_tokens": raw_ceiling,
            "acknowledge_over_estimate": ack,
            "ceiling_source": "explicit",
        }
    template_branch = document.get("branch_budget")
    if not isinstance(template_branch, Mapping):
        raise TemplateError("TEMPLATE_BUDGET_MISSING", "template has no branch_budget")
    if branch_budget is not None:
        if not isinstance(branch_budget, Mapping):
            raise TemplateError("TEMPLATE_BUDGET", "branch_budget must be an object")
        for key in ("max_per_lens", "max_total", "max_waves"):
            if branch_budget.get(key) != template_branch.get(key):
                raise TemplateError(
                    "TEMPLATE_BUDGET",
                    f"branch_budget.{key} does not match the template",
                )
    template_context = document.get("context_budget")
    if not isinstance(template_context, Mapping):
        raise TemplateError("TEMPLATE_BUDGET_MISSING", "template has no context_budget")
    if context_budget is not None:
        if not isinstance(context_budget, Mapping) or context_budget.get(
            "warn_threshold"
        ) != template_context.get("warn_threshold"):
            raise TemplateError(
                "TEMPLATE_BUDGET",
                "context_budget does not match the template",
            )
    slot_ids = [str(slot["slot_id"]) for slot in chosen]
    from .search_plan import member_plan, normalize_search_plan
    applied_search_plan = (normalize_search_plan(document["search_plan"])
                           if "search_plan" in document else normalize_search_plan())
    unknown_plan_slots = set(applied_search_plan["members"]) - {str(slot["slot_id"]) for slot in slots}
    if unknown_plan_slots:
        raise TemplateError("TEMPLATE_SEARCH_PLAN", f"unknown search-plan slot IDs: {sorted(unknown_plan_slots)}")
    applied_search_plan["members"] = {slot: mode for slot, mode in applied_search_plan["members"].items() if slot in slot_ids}
    if search_plan is not None and normalize_search_plan(search_plan) != applied_search_plan:
        raise TemplateError("TEMPLATE_SEARCH_PLAN", "search_plan does not match the selected template slots")
    applied_policy = _applied_tool_policy(document, set(slot_ids))
    if tool_policy is not None and (
        not isinstance(tool_policy, Mapping) or not _same_policy(tool_policy, applied_policy)
    ):
        raise TemplateError(
            "TEMPLATE_TOOL_POLICY",
            "tool_policy does not match the template",
        )
    template_id = str(document["template_id"])
    version = str(document["version"])
    snapshots = [
        render_profile(template_id=template_id, slot=slot, topic=topic,
                       defaults_version=document.get("profile_defaults_version", 1),
                       resolved_plan=member_plan({"search_plan": applied_search_plan,
                           "tool_policy": applied_policy}, member_id=str(slot["slot_id"])))
        for slot, topic in zip(chosen, topics)
    ]
    topology = "SINGLE" if len(chosen) == 1 else str(document.get("topology") or "PANEL")
    if topology not in {"PANEL", "BATCHES", "BATCH"}:
        topology = "PANEL"
    return {
        "question": text,
        "topics": topics,
        "slot_ids": slot_ids,
        "snapshots": snapshots,
        "topology": topology,
        "roster_id": f"template-{template_id}-{version}-{len(chosen)}",
        "selection_reason": f"Expanded from roster template {template_id}@{version}.",
        "non_substitutability_reason": (
            "Each capability covers a different part of the question."
            if topology == "PANEL"
            else None
        ),
        "usage_budget": applied_usage,
        "branch_budget": {
            "max_per_lens": template_branch["max_per_lens"],
            "max_total": template_branch["max_total"],
            "max_waves": template_branch["max_waves"],
        },
        "context_budget": {"warn_threshold": template_context["warn_threshold"]},
        "tool_policy": applied_policy,
        "search_plan": applied_search_plan,
        "template": {
            "template_id": template_id,
            "version": version,
            "content_sha256": str(document["content_sha256"]),
        },
    }
