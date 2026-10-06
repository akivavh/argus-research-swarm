"""Declared BATCHES lots: causal groups, not arithmetic splits.

A lot is the unit the launcher understands — a session plus the subagents it
spawned, a PR plus its comments, a question plus its links. The worker ceiling
is a constraint each lot must fit; it is not how lots are cut. A lot that does
not fit fails at intake naming that lot. The engine does not fragment it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .local_sources import declared_local_source_paths
from .models import IntakeError, ResearchMode, is_batch_mode, unsupported_fields_message

BATCHES_SYNTHESIS_BRANCH_ID = "branch:batches-synthesis"

PARTITION_SHAPE_OVERLAY_LINES: tuple[str, ...] = (
    "This BATCHES lot is partial: partition_shape.lot_index of partition_shape.lot_count.",
    "You received partition_shape.assigned_source_count of partition_shape.run_source_count local sources.",
    "The rest belong to other lots. Do not treat unassigned sources as missing from the world.",
    "Do not read sibling lots. Coverage facts are not a writable map between workers.",
)


def build_partition_shape(
    *,
    lot: Mapping[str, Any],
    lots: Sequence[Mapping[str, Any]],
    assigned_source_count: int,
    run_source_count: int,
) -> dict[str, Any]:
    """Host-owned shape of the split. No sibling source ids, no conclusions.

    lot_index follows declared lots order, not which worker finished first.
    """

    lot_id = str(lot.get("lot_id") or "").strip()
    lot_ids = [str(item.get("lot_id") or "").strip() for item in lots]
    return {
        "lot_id": lot_id,
        "lot_index": lot_ids.index(lot_id) + 1 if lot_id in lot_ids else 0,
        "lot_count": len(lot_ids),
        "assigned_source_count": int(assigned_source_count),
        "run_source_count": int(run_source_count),
    }


def normalize_lots(
    value: Any,
    *,
    declared_local_sources: Sequence[str],
    declared_seed_urls: Sequence[str],
    mode: ResearchMode | str,
) -> tuple[dict[str, Any], ...]:
    """Validate declared lots against the request's local_sources and seed_urls."""

    if value is None:
        if is_batch_mode(mode) and declared_local_sources:
            raise IntakeError(
                "BATCHES requires declared lots so each causal group stays whole. "
                "Add `lots` mapping lot_id to local_sources (and optional seed_urls).",
                code="LOTS_REQUIRED",
            )
        return ()
    topology = str(mode).upper()
    if topology in {"PANEL", "SINGLE"}:
        raise IntakeError(
            "lots are only valid for BATCHES; PANEL replicates the full corpus "
            "across distinct lenses on purpose.",
            code="LOTS_ONLY_FOR_BATCHES",
        )
    if not isinstance(value, list) or not value:
        raise IntakeError(
            "lots must be a non-empty array of lot objects",
            code="INVALID_LOTS",
        )
    lots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    assigned_paths: list[str] = []
    assigned_urls: list[str] = []
    for index, raw in enumerate(value):
        label = f"lots[{index}]"
        if not isinstance(raw, Mapping):
            raise IntakeError(f"{label} must be an object", code="INVALID_LOTS")
        extra = set(raw) - {"lot_id", "local_sources", "seed_urls", "member_id"}
        if extra:
            raise IntakeError(
                unsupported_fields_message(
                    label,
                    extra,
                    {"lot_id", "local_sources", "seed_urls", "member_id"},
                ),
                code="INVALID_LOTS",
            )
        lot_id = str(raw.get("lot_id") or "").strip()
        if not lot_id:
            raise IntakeError(f"{label}.lot_id is required", code="INVALID_LOTS")
        if lot_id in seen_ids:
            raise IntakeError(
                f"duplicate lot_id {lot_id!r}",
                code="INVALID_LOTS",
            )
        seen_ids.add(lot_id)
        paths = declared_local_source_paths(raw.get("local_sources") or [])
        from .intake import _seed_urls

        urls = _seed_urls(raw.get("seed_urls")) if raw.get("seed_urls") is not None else ()
        member_id = raw.get("member_id")
        if member_id is not None:
            member_id = str(member_id).strip()
            if not member_id:
                raise IntakeError(f"{label}.member_id is empty", code="INVALID_LOTS")
        if not paths and not urls:
            raise IntakeError(
                f"{label} ({lot_id}) has no local_sources or seed_urls",
                code="INVALID_LOTS",
            )
        assigned_paths.extend(paths)
        assigned_urls.extend(urls)
        lot: dict[str, Any] = {
            "lot_id": lot_id,
            "local_sources": list(paths),
            "seed_urls": list(urls),
        }
        if member_id:
            lot["member_id"] = member_id
        lots.append(lot)

    declared_paths = list(declared_local_sources)
    if sorted(assigned_paths) != sorted(declared_paths):
        raise IntakeError(
            "union of lots.local_sources must equal request.local_sources with no overlap",
            code="LOT_SOURCE_MISMATCH",
        )
    if len(assigned_paths) != len(set(assigned_paths)):
        raise IntakeError(
            "lots must not overlap local_sources; each file belongs to one causal group",
            code="LOT_OVERLAP",
        )
    if declared_seed_urls:
        if sorted(assigned_urls) != sorted(declared_seed_urls):
            raise IntakeError(
                "union of lots.seed_urls must equal request.seed_urls with no overlap",
                code="LOT_SOURCE_MISMATCH",
            )
    if len(assigned_urls) != len(set(assigned_urls)):
        raise IntakeError(
            "lots must not overlap seed_urls",
            code="LOT_OVERLAP",
        )
    return tuple(lots)


def assign_lots_to_members(
    lots: Sequence[Mapping[str, Any]],
    members: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Map roster member_id → lot. Order zip unless every lot names member_id."""

    member_ids = [str(item["member_id"]) for item in members]
    named = [lot.get("member_id") for lot in lots]
    if any(named):
        if not all(isinstance(item, str) and item for item in named):
            raise IntakeError(
                "every lot must name member_id when any lot does",
                code="LOT_MEMBER_MISMATCH",
            )
        if sorted(named) != sorted(member_ids):
            raise IntakeError(
                "lots.member_id must match the BATCHES roster member_id set exactly",
                code="LOT_MEMBER_MISMATCH",
            )
        return {str(lot["member_id"]): lot for lot in lots}
    if len(lots) != len(members):
        raise IntakeError(
            f"BATCHES roster has {len(members)} members but {len(lots)} lots; "
            "declare one lot per member or set lot.member_id",
            code="LOT_MEMBER_MISMATCH",
        )
    return {member_id: lot for member_id, lot in zip(member_ids, lots)}


def reject_lots_over_budget(
    lots: Sequence[Mapping[str, Any]],
    path_bytes: Mapping[str, int],
    *,
    ceiling: int | None = None,
) -> None:
    """Fail closed naming the lot that does not fit under the worker ceiling."""

    from . import local_sources as local_source_module

    limit = (
        local_source_module.MAX_LOCAL_SOURCE_TOTAL_BYTES
        if ceiling is None
        else ceiling
    )
    for lot in lots:
        lot_id = str(lot["lot_id"])
        total = 0
        for path in lot.get("local_sources") or []:
            try:
                total += int(path_bytes[str(path)])
            except KeyError as exc:
                raise IntakeError(
                    f"lot {lot_id!r} names a local source the host did not freeze: {path}",
                    code="LOT_SOURCE_MISMATCH",
                ) from exc
        source_count = len(lot.get("local_sources") or [])
        estimated = local_source_module.estimated_local_source_prompt_bytes(
            total, source_count
        )
        if total > limit or estimated > local_source_module.MAX_WORKER_PROMPT_BYTES:
            raise IntakeError(
                f"lot {lot_id!r} exceeds the worker prompt budget: "
                f"{source_count} local sources, {total} content bytes, "
                f"estimated {estimated} prompt bytes, "
                f"limit {local_source_module.MAX_WORKER_PROMPT_BYTES} bytes "
                f"({local_source_module.GROK_46_INPUT_BUDGET_TOKENS} tokens, "
                "grok-4.6 [input_too_large] budget observed 2026-08-28/29), "
                f"content cap {limit} bytes"
                f"{'' if total <= limit else f', excess {total - limit} content bytes'}. "
                "The engine does not split a causal group; shrink the lot or add members.",
                code="LOT_EXCEEDS_WORKER_BUDGET",
            )


def documents_for_lot(
    lot: Mapping[str, Any],
    bundle: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    rows = list(bundle.get("sources") or [])
    documents = list(bundle.get("documents") or [])
    by_path = {
        str(row.get("request_path")): dict(doc)
        for row, doc in zip(rows, documents)
        if isinstance(row, Mapping) and isinstance(doc, Mapping)
    }
    return tuple(by_path[str(path)] for path in lot.get("local_sources") or [])


def seed_urls_for_lot(lot: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(str(item) for item in (lot.get("seed_urls") or []) if item)
