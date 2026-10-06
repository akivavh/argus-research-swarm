"""Per-run native tool policy declared on research-request.v1.

Allow/deny lists apply to Grok's native research surfaces (WebSearch, WebFetch,
XSearch). The host intersects them with the invocation's tool contract, withholds
denied tools from the worker session, and rejects a trace that still calls one.

``retrieval`` is the owner's declared intent for that surface: ``web`` (the
default) keeps discovery, ``none`` is an offline run. Outside BATCHES it is the
only way to reach an offline dispatch; attachments alone no longer imply one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .models import IntakeError, unsupported_fields_message


NATIVE_RESEARCH_TOOLS = ("WebSearch", "WebFetch", "XSearch")
NATIVE_RESEARCH_TOOL_SET = frozenset(NATIVE_RESEARCH_TOOLS)
TOOL_POLICY_VIOLATION = "TOOL_POLICY_VIOLATION"
# Local mirror of provider.TOOL_CONTRACTS; provider imports this module.
TOOL_CONTRACT_NAMES = frozenset({"WEB", "NONE", "ASSIGNED"})

RETRIEVAL_WEB = "web"
RETRIEVAL_NONE = "none"
RETRIEVAL_MODES = (RETRIEVAL_WEB, RETRIEVAL_NONE)
DEFAULT_RETRIEVAL = RETRIEVAL_WEB


def normalize_retrieval(value: Any) -> str:
    """Validate the declared retrieval intent; omitted means ``web``."""

    if value is None:
        return DEFAULT_RETRIEVAL
    if not isinstance(value, str):
        raise IntakeError(f"retrieval must be one of {list(RETRIEVAL_MODES)}")
    parsed = value.strip().casefold()
    if parsed not in RETRIEVAL_MODES:
        raise IntakeError(f"retrieval must be one of {list(RETRIEVAL_MODES)}")
    return parsed


def retrieval_intent(request: Mapping[str, Any] | None) -> str:
    """Retrieval intent of a request payload, defaulting to ``web``.

    A request sealed before this field existed reads as ``web``; the offline
    dispatch it may have taken was an inference, and inferences are not
    reproduced from an artifact that never declared one.
    """

    if not isinstance(request, Mapping):
        return DEFAULT_RETRIEVAL
    raw = request.get("retrieval")
    if raw is None:
        return DEFAULT_RETRIEVAL
    try:
        return normalize_retrieval(raw)
    except IntakeError:
        return DEFAULT_RETRIEVAL


def _tool_name_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise IntakeError(f"{field} must be an array of tool names")
    output: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise IntakeError(f"{field}[{index}] must be a non-empty string")
        name = item.strip()
        if name not in NATIVE_RESEARCH_TOOL_SET:
            raise IntakeError(
                f"{field}[{index}] must be one of {list(NATIVE_RESEARCH_TOOLS)}"
            )
        if name in seen:
            raise IntakeError(f"{field} contains duplicate {name}")
        seen.add(name)
        output.append(name)
    return output


def _layer(value: Any, field: str, *, allow_members: bool = False) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise IntakeError(f"{field} must be an object")
    allowed_keys = {"allow", "deny", "members"} if allow_members else {"allow", "deny"}
    unknown = set(value) - allowed_keys
    if unknown:
        raise IntakeError(unsupported_fields_message(field, unknown, allowed_keys))
    layer: dict[str, Any] = {}
    if "allow" in value:
        layer["allow"] = _tool_name_list(value.get("allow"), f"{field}.allow")
    if "deny" in value:
        layer["deny"] = _tool_name_list(value.get("deny"), f"{field}.deny")
    return layer


def normalize_tool_policy(value: Any) -> dict[str, Any] | None:
    """Validate and normalize a request tool_policy, or None if omitted."""

    if value is None:
        return None
    layer = _layer(value, "tool_policy", allow_members=True)
    members_raw = value.get("members") if isinstance(value, Mapping) else None
    members: dict[str, Any] = {}
    if members_raw is not None:
        if not isinstance(members_raw, Mapping):
            raise IntakeError(
                "tool_policy.members must be an object keyed by member_id"
            )
        for member_id, child in members_raw.items():
            if not isinstance(member_id, str) or not member_id.strip():
                raise IntakeError(
                    "tool_policy.members keys must be non-empty member_id strings"
                )
            parsed = _layer(child, f"tool_policy.members.{member_id.strip()}")
            if not parsed:
                raise IntakeError(
                    f"tool_policy.members.{member_id.strip()} must declare allow or deny"
                )
            members[member_id.strip()] = parsed
        layer["members"] = members
    if not layer:
        raise IntakeError("tool_policy must declare allow, deny, or members")
    return layer


def unknown_tool_policy_members(
    policy: Mapping[str, Any] | None,
    roster_members: Sequence[Mapping[str, Any]] | None,
) -> list[str]:
    if not policy:
        return []
    declared = policy.get("members")
    if not isinstance(declared, Mapping) or not declared:
        return []
    known = {
        str(row.get("member_id") or "")
        for row in (roster_members or ())
        if isinstance(row, Mapping)
    }
    known.discard("")
    return sorted(str(member_id) for member_id in declared if member_id not in known)


def _contract_native_tools(tool_contract: str) -> frozenset[str]:
    if tool_contract == "NONE":
        return frozenset()
    if tool_contract == "ASSIGNED":
        return frozenset({"WebFetch"})
    return frozenset(NATIVE_RESEARCH_TOOL_SET)


def resolve_allowed_native_tools(
    tool_contract: str,
    policy: Mapping[str, Any] | None,
    *,
    member_id: str | None = None,
) -> frozenset[str] | None:
    """Effective native tools for one worker, or None when no policy was declared."""

    if not policy:
        return None
    effective = set(_contract_native_tools(tool_contract))
    allow = policy.get("allow")
    if allow is not None:
        effective &= set(allow)
    effective -= set(policy.get("deny") or ())
    if member_id:
        overlay = (policy.get("members") or {}).get(member_id)
        if isinstance(overlay, Mapping):
            if overlay.get("allow") is not None:
                effective &= set(overlay["allow"])
            effective -= set(overlay.get("deny") or ())
    return frozenset(effective)


def dispatched_tool_contracts(
    provider_receipts: Sequence[Mapping[str, Any]] | None,
) -> list[str]:
    """Tool contracts the run actually dispatched, one per provider receipt.

    A receipt with no ``tool_contract`` predates the field, when WEB was the
    only dispatch; an empty list means nothing was dispatched at all.
    """

    contracts: list[str] = []
    for row in provider_receipts or ():
        if not isinstance(row, Mapping):
            continue
        declared = str(row.get("tool_contract") or "").upper()
        contracts.append(declared if declared in TOOL_CONTRACT_NAMES else "WEB")
    return contracts


def applied_native_tools(
    policy: Mapping[str, Any] | None,
    *,
    provider_receipts: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Native tools the run dispatched, after allow/deny; used on the receipt.

    Derived from the contracts on the provider receipts, never from an assumed
    WEB contract: a run dispatched under NONE reports no tools even when the
    request declared an allow list (issue #124).
    """

    effective: set[str] = set()
    for contract in dispatched_tool_contracts(provider_receipts):
        allowed = resolve_allowed_native_tools(contract, policy)
        if allowed is None:
            allowed = _contract_native_tools(contract)
        effective |= set(allowed)
    return [name for name in NATIVE_RESEARCH_TOOLS if name in effective]


def receipt_tool_policy(
    policy: Mapping[str, Any] | None,
    *,
    provider_receipts: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    if not policy:
        return None
    echoed = dict(policy)
    echoed["applied_native_tools"] = applied_native_tools(
        policy, provider_receipts=provider_receipts
    )
    return echoed


def used_native_tools(
    tool_names: Iterable[str],
    receipts: Sequence[Mapping[str, Any]] = (),
    artifacts: Sequence[Any] = (),
) -> set[str]:
    used: set[str] = {str(name) for name in tool_names if name}
    for row in receipts:
        if isinstance(row, Mapping):
            name = row.get("tool_name")
            if name:
                used.add(str(name))
    for item in artifacts:
        name = getattr(item, "tool_name", None)
        if name:
            used.add(str(name))
        elif isinstance(item, Mapping) and item.get("tool_name"):
            used.add(str(item["tool_name"]))
    return used


def require_native_tool_policy(
    *,
    tool_names: Iterable[str],
    receipts: Sequence[Mapping[str, Any]] = (),
    artifacts: Sequence[Any] = (),
    allowed_native_tools: Sequence[str] | None,
) -> None:
    """Reject a worker result that used a native tool the request denied."""

    if allowed_native_tools is None:
        return
    allowed = frozenset(allowed_native_tools)
    denied = sorted(
        name
        for name in used_native_tools(tool_names, receipts, artifacts)
        if name in NATIVE_RESEARCH_TOOL_SET and name not in allowed
    )
    if not denied:
        return
    from .provider import ProviderError

    raise ProviderError(
        TOOL_POLICY_VIOLATION,
        f"worker called denied tool(s): {denied}",
    )
