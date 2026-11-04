"""Sealed discovery intent, permission resolution and retained-call observations.

This module grants no tool and runs no work. Missing intent on an archived
request stays legacy; only new intake materializes the X-first default.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from .models import IntakeError
from .tool_policy import NATIVE_RESEARCH_TOOLS, resolve_allowed_native_tools

SEARCH_PLANS = ("x_first", "parallel", "web_first")
_MISSING = object()


def normalize_search_plan(value: Any = _MISSING) -> dict[str, Any]:
    if value is _MISSING:
        value = {}
    if not isinstance(value, Mapping) or set(value) - {"default", "members"}:
        raise IntakeError("search_plan requires default and/or members", code="SEARCH_PLAN_INVALID")
    default = value.get("default", "x_first")
    members = value.get("members", {})
    if default not in SEARCH_PLANS or not isinstance(default, str) or not isinstance(members, Mapping):
        raise IntakeError("search_plan default must be x_first, parallel, or web_first; members must be an object", code="SEARCH_PLAN_INVALID")
    parsed = {}
    for member_id, mode in members.items():
        if (not isinstance(member_id, str) or not member_id.strip()
                or member_id != member_id.strip() or not isinstance(mode, str) or mode not in SEARCH_PLANS):
            raise IntakeError("search_plan.members requires exact member IDs and search-plan values", code="SEARCH_PLAN_INVALID")
        parsed[member_id] = mode
    return {"default": default, "members": dict(sorted(parsed.items()))}


def member_plan(request: Mapping[str, Any], *, member_id: str | None = None,
                tool_contract: str = "WEB", allowed: Sequence[str] | None = None,
                phase: str = "discovery") -> dict[str, Any]:
    raw = request.get("search_plan")
    if raw is None:
        return {"requested": None, "effective": None, "applicability": "not_applicable",
                "reason": "legacy_unspecified", "allowed_native_tools": [], "plan_required_tools": []}
    plan = normalize_search_plan(raw)
    mode = plan["members"].get(member_id, plan["default"])
    native = list(allowed) if allowed is not None else list(NATIVE_RESEARCH_TOOLS)
    if tool_contract == "NONE":
        native = []
    elif tool_contract == "ASSIGNED":
        native = [name for name in native if name == "WebFetch"]
    policy_allowed = resolve_allowed_native_tools(tool_contract, request.get("tool_policy"), member_id=member_id)
    if policy_allowed is not None:
        native = [name for name in native if name in policy_allowed]
    reason = None
    if phase != "discovery":
        reason = f"{phase}_phase"
    elif tool_contract == "NONE":
        reason, native = "offline_contract", []
    elif tool_contract == "ASSIGNED":
        reason, native = "assigned_lot", [name for name in native if name == "WebFetch"]
    required = []
    if reason is None:
        needed = {"XSearch", "WebFetch"} if mode in {"x_first", "parallel"} else set()
        if mode == "parallel":
            needed.add("WebSearch")
        denied = needed - set(native)
        if denied:
            raise IntakeError(
                f"search_plan {mode} for {member_id or 'principal'} contradicts tool_policy: "
                f"{sorted(denied)} unavailable; select web_first explicitly or a compatible policy",
                code="SEARCH_PLAN_TOOL_POLICY_CONFLICT")
        required = (["XSearch", "WebSearch"] if mode == "parallel" else
                    ["XSearch"] if mode == "x_first" else
                    ["WebSearch"] if "WebSearch" in native else
                    ["WebFetch"] if "WebFetch" in native else [])
    return {"requested": mode, "effective": None if reason else mode,
            "applicability": "not_applicable" if reason else "applies", "reason": reason,
            "allowed_native_tools": sorted(native), "plan_required_tools": required}


def resolve_search_plan(request: Mapping[str, Any], roster: Mapping[str, Any] | None) -> dict[str, Any]:
    if "search_plan" not in request:
        return {"declared": None, "resolved": {}, "reason": "legacy_unspecified"}
    declared = normalize_search_plan(request["search_plan"])
    members = list((roster or {}).get("members") or [])
    known = {str(row["member_id"]) for row in members}
    unknown = sorted(set(declared["members"]) - known)
    if unknown:
        raise IntakeError(f"search_plan.members names unknown member_id(s): {unknown}", code="SEARCH_PLAN_UNKNOWN_MEMBER")
    topology = str((roster or {}).get("topology") or request.get("mode") or "AUTO")
    offline = request.get("retrieval") == "none"
    lots = list(request.get("lots") or [])
    lot_by_member = {}
    if lots and members and topology in {"BATCH", "BATCHES"}:
        from .lots import assign_lots_to_members
        lot_by_member = assign_lots_to_members(lots, members)
    resolved = {}
    for index, row in enumerate(members or [{"member_id": "principal"}]):
        member_id = str(row["member_id"])
        contract = "NONE" if offline else "WEB"
        if topology in {"BATCH", "BATCHES"}:
            contract = "ASSIGNED" if (lot_by_member.get(member_id) or {}).get("seed_urls") else "NONE"
        allowed = resolve_allowed_native_tools(contract, request.get("tool_policy"), member_id=member_id)
        resolved[member_id] = member_plan(request, member_id=member_id, tool_contract=contract,
                                        allowed=sorted(allowed) if allowed is not None else None)
    body = {"declared": declared, "roster_sha256": (roster or {}).get("roster_sha256"),
            "resolved": resolved}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()
    return {**body, "plan_sha256": digest}


def observe_plan_calls(mode: str | None, receipts: Sequence[Mapping[str, Any]],
                       required_tools: Sequence[str] | None = None) -> dict[str, Any]:
    rows = {}
    for row in receipts:
        if row.get("tool_name") in NATIVE_RESEARCH_TOOLS and row.get("call_id"):
            rows[str(row["call_id"])] = row
    calls = list(rows.values())
    attempted = {name: sum(row.get("tool_name") == name for row in calls) for name in NATIVE_RESEARCH_TOOLS}
    completed = {name: sum(row.get("tool_name") == name and row.get("status") in {"completed", "success"} for row in calls) for name in NATIVE_RESEARCH_TOOLS}
    failed = {name: sum(row.get("tool_name") == name and row.get("status") in {"failed", "error", "denied"} for row in calls) for name in NATIVE_RESEARCH_TOOLS}
    required = list(required_tools) if required_tools is not None else (["XSearch", "WebSearch"] if mode == "parallel" else ["XSearch"] if mode == "x_first" else ["WebSearch"])
    missing = [name for name in required if not attempted[name]] if mode else []
    compliance = "not_applicable" if mode is None else "missing_tools" if missing else "order_unobservable"
    if (mode and not missing and calls and not any(row.get("order_unobservable") for row in calls)
            and all(type(row.get("sequence")) is int for row in calls)):
        ordered = sorted(calls, key=lambda row: row["sequence"])
        if len({row["sequence"] for row in ordered}) == len(ordered):
            if mode == "parallel":
                first_turn = ordered[0].get("assistant_turn_id")
                if first_turn is not None and all(row.get("assistant_turn_id") is not None for row in ordered):
                    first_tools = {row["tool_name"] for row in ordered if row["assistant_turn_id"] == first_turn}
                    compliance = "satisfied" if set(required) <= first_tools else "wrong_first_turn"
            else:
                compliance = "satisfied" if ordered[0]["tool_name"] in required else "wrong_first_action"
    return {"compliance": compliance, "missing_tools": missing, "attempted_calls": attempted,
            "completed_calls": completed, "failed_calls": failed}


def first_action(plan: Mapping[str, Any]) -> str | None:
    mode = plan.get("effective")
    if mode == "x_first":
        return "Your first action must be an XSearch tool call, before text, plans, or JSON. Then follow kept X leads on primary web pages."
    if mode == "parallel":
        return "Your first research turn must call both XSearch and WebSearch, before text, plans, or JSON. Then follow kept X leads on primary web pages."
    if mode == "web_first":
        tool = next(iter(plan.get("plan_required_tools") or []), None)
        if tool == "WebFetch":
            return "Use WebFetch first on a permitted known URL; if none is available, emit an explicit gap without inventing a URL."
        return f"Your first action must be a {tool} tool call, before text, plans, or JSON." if tool else "No native discovery tools are available; use only permitted material."
    return None
