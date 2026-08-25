"""Deterministic, auditable rules for SINGLE/BATCH/PANEL promotion."""

from __future__ import annotations

from collections.abc import Iterable

from .models import (
    BranchStatus,
    Capability,
    EvidenceBranch,
    ResearchMode,
    RouteDecision,
    RouteValidationError,
    is_batch_mode,
)


_ROUTABLE = {BranchStatus.PENDING.value, BranchStatus.LEASED.value, BranchStatus.RUNNING.value}


def _mode(value: ResearchMode | str) -> ResearchMode:
    try:
        return value if isinstance(value, ResearchMode) else ResearchMode(str(value).upper())
    except ValueError as exc:
        raise RouteValidationError(f"unknown research mode: {value!r}") from exc


def _capability(value: Capability | str) -> str:
    try:
        return Capability(str(value)).value
    except ValueError as exc:
        raise RouteValidationError(f"unknown branch capability: {value!r}") from exc


def _validate_graph(branches: tuple[EvidenceBranch, ...]) -> None:
    ids: set[str] = set()
    parents: dict[str, str | None] = {}
    for branch in branches:
        if not branch.branch_id or not branch.branch_id.strip():
            raise RouteValidationError("branch_id must be non-empty")
        if branch.branch_id in ids:
            raise RouteValidationError(f"duplicate branch_id: {branch.branch_id}")
        ids.add(branch.branch_id)
        parents[branch.branch_id] = branch.parent_branch_id
        _capability(branch.capability)
        if not branch.objective or not branch.objective.strip():
            raise RouteValidationError(f"branch {branch.branch_id} has no objective")
        try:
            BranchStatus(str(branch.status))
        except ValueError as exc:
            raise RouteValidationError(
                f"branch {branch.branch_id} has unknown status {branch.status!r}"
            ) from exc
        if branch.parent_branch_id == branch.branch_id:
            raise RouteValidationError(f"branch {branch.branch_id} is its own parent")

    # Missing parents are allowed because the router can receive only the active
    # frontier.  Cycles wholly visible in that frontier are still rejected.
    for branch_id in ids:
        seen: set[str] = set()
        cursor: str | None = branch_id
        while cursor in parents:
            if cursor in seen:
                raise RouteValidationError(f"branch lineage contains a cycle at {cursor}")
            seen.add(cursor)
            cursor = parents[cursor]


def _active_unique(branches: tuple[EvidenceBranch, ...]) -> tuple[EvidenceBranch, ...]:
    """Return the routable frontier with semantic duplicates collapsed."""

    output: list[EvidenceBranch] = []
    signatures: set[tuple[object, ...]] = set()
    for branch in branches:
        if str(branch.status) not in _ROUTABLE:
            continue
        signature = (
            _capability(branch.capability),
            " ".join(branch.objective.casefold().split()),
            tuple(sorted(set(branch.source_ids))),
            branch.parent_branch_id,
        )
        if signature not in signatures:
            signatures.add(signature)
            output.append(branch)
    return tuple(output)


def _is_ancestor(
    possible_ancestor: str, branch_id: str, by_id: dict[str, EvidenceBranch]
) -> bool:
    cursor = by_id.get(branch_id)
    visited: set[str] = set()
    while cursor and cursor.parent_branch_id and cursor.parent_branch_id not in visited:
        if cursor.parent_branch_id == possible_ancestor:
            return True
        visited.add(cursor.parent_branch_id)
        cursor = by_id.get(cursor.parent_branch_id)
    return False


def _independent(branches: tuple[EvidenceBranch, ...]) -> bool:
    by_id = {branch.branch_id: branch for branch in branches}
    for left in branches:
        for right in branches:
            if left is right:
                continue
            if _is_ancestor(left.branch_id, right.branch_id, by_id):
                return False
    return True


def validate_route(
    branches: Iterable[EvidenceBranch], mode: ResearchMode | str
) -> RouteDecision:
    """Validate an explicit route and return its canonical decision record.

    A logical branch is not a worker.  SINGLE may therefore retain many logical
    branches; BATCH/PANEL are the only modes that authorize sibling sessions.
    """

    all_branches = tuple(branches)
    _validate_graph(all_branches)
    selected = _active_unique(all_branches)
    requested = _mode(mode)
    if requested is ResearchMode.AUTO:
        return choose_route(all_branches, ResearchMode.AUTO)

    capabilities = tuple(_capability(branch.capability) for branch in selected)
    branch_ids = tuple(branch.branch_id for branch in selected)
    if requested is ResearchMode.SINGLE:
        return RouteDecision(
            mode=ResearchMode.SINGLE,
            branch_ids=branch_ids,
            capabilities=capabilities,
            reason="One principal session owns the logical frontier; no sibling worker is authorized.",
            promoted=False,
        )

    if len(selected) < 2:
        raise RouteValidationError(f"{requested.value} requires at least two non-duplicate branches")
    if not _independent(selected):
        raise RouteValidationError(
            f"{requested.value} cannot materialize an ancestor and its descendant concurrently"
        )

    unique_capabilities = set(capabilities)
    if is_batch_mode(requested):
        if len(unique_capabilities) != 1:
            raise RouteValidationError(
                f"{requested.value} requires the same capability on every branch"
            )
        return RouteDecision(
            mode=requested,
            branch_ids=branch_ids,
            capabilities=capabilities,
            reason="Independent branches share one capability and may run as a homogeneous wave.",
            promoted=True,
        )

    if len(unique_capabilities) < 2:
        raise RouteValidationError("PANEL requires at least two non-substitutable capabilities")
    missing_reason = [
        branch.branch_id for branch in selected if not (branch.why_non_substitutable or "").strip()
    ]
    if missing_reason:
        raise RouteValidationError(
            "PANEL requires why_non_substitutable for every role: " + ", ".join(missing_reason)
        )
    return RouteDecision(
        mode=ResearchMode.PANEL,
        branch_ids=branch_ids,
        capabilities=capabilities,
        reason="The frontier contains independently justified, non-substitutable capabilities.",
        promoted=True,
    )


def choose_route(
    branches: Iterable[EvidenceBranch], requested_mode: ResearchMode | str = ResearchMode.AUTO
) -> RouteDecision:
    """Choose the minimum sufficient operational topology.

    AUTO remains SINGLE unless the discovered frontier proves that materialized
    sibling sessions are justified.  It never infers missing PANEL rationale.
    """

    all_branches = tuple(branches)
    requested = _mode(requested_mode)
    if requested is not ResearchMode.AUTO:
        return validate_route(all_branches, requested)

    _validate_graph(all_branches)
    selected = _active_unique(all_branches)
    if len(selected) < 2 or not _independent(selected):
        return validate_route(all_branches, ResearchMode.SINGLE)

    capabilities = {_capability(branch.capability) for branch in selected}
    if len(capabilities) == 1:
        return validate_route(all_branches, ResearchMode.BATCH)

    if all((branch.why_non_substitutable or "").strip() for branch in selected):
        return validate_route(all_branches, ResearchMode.PANEL)

    decision = validate_route(all_branches, ResearchMode.SINGLE)
    return RouteDecision(
        mode=decision.mode,
        branch_ids=decision.branch_ids,
        capabilities=decision.capabilities,
        reason=(
            "Distinct capabilities were discovered, but PANEL remains unproven until every role "
            "records why it is non-substitutable."
        ),
        promoted=False,
    )
