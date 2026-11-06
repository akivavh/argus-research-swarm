"""Explicit admission for the stock deep-research worker spike (Refs #173)."""

from collections.abc import Mapping
from typing import Any

from .models import IntakeError


def normalize_native_workflow(value: Any, request: Mapping[str, Any]) -> dict[str, int]:
    def reject(reason: str) -> None:
        raise IntakeError(f"native_workflow: {reason}", code="NATIVE_WORKFLOW_UNSUPPORTED")

    if not isinstance(value, Mapping) or set(value) != {"breadth", "agent_budget"}:
        reject("requires exactly breadth and agent_budget")
    # The pinned stock script only honors breadth in [2, 6]; other numbers
    # silently select its default of four. Never seal an unenforced value.
    breadth, budget = value.get("breadth"), value.get("agent_budget")
    if type(breadth) is not int or not 2 <= breadth <= 6:
        reject("breadth must be an integer from 2 through 6")
    if type(budget) is not int or not 1 <= budget <= 2**63 - 1:
        reject("agent_budget must be a positive native signed integer")
    if str(request.get("mode", "AUTO")).upper() != "SINGLE":
        reject("the spike requires explicit SINGLE mode")
    if request.get("retrieval", "web") != "web":
        reject("the qualified native profile requires web retrieval")
    ceiling = request.get("usage_budget")
    if not isinstance(ceiling, Mapping) or type(ceiling.get("max_total_tokens")) is not int:
        reject("an explicit usage_budget.max_total_tokens is required")
    if ceiling["max_total_tokens"] <= 0:
        reject("usage_budget.max_total_tokens must be positive")
    branches = request.get("branch_budget") or {}
    if not isinstance(branches, Mapping) or any(v != 0 for v in branches.values()):
        reject("the spike requires a zero branch budget")
    verification = request.get("verification") or {}
    if not isinstance(verification, Mapping) or verification.get("mode", "off") != "off":
        reject("the spike requires verification mode off")
    if request.get("tool_policy") or request.get("campaign"):
        reject("per-tool policies and campaign family reservations are not qualified")
    return {"breadth": breadth, "agent_budget": budget}
