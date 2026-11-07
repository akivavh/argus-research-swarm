"""Sealed per-run usage budget: defaults, estimate, and width rules.

Older research-request versions remain accepted input. New intake seals v1.3
with a search plan and usage budget. The shared-research-contract stays v1.2.0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .models import IntakeError, unsupported_fields_message


REQUEST_SCHEMA_V1 = "research-request.v1"
REQUEST_SCHEMA_V1_1 = "research-request.v1.1"
REQUEST_SCHEMA_V1_2 = "research-request.v1.2"
REQUEST_SCHEMA_V1_3 = "research-request.v1.3"
REQUEST_SCHEMA_V1_4 = "research-request.v1.4"
ACCEPTED_REQUEST_SCHEMAS = frozenset(
    {REQUEST_SCHEMA_V1, REQUEST_SCHEMA_V1_1, REQUEST_SCHEMA_V1_2, REQUEST_SCHEMA_V1_3,
     REQUEST_SCHEMA_V1_4}
)

DEFAULT_USAGE_CEILING_TOKENS = 50_000_000
EXPLICIT_128_MIN_TOKENS = 200_000_000
DEFAULT_WEEKLY_POOL_TOKENS = 1_050_000_000
WEEKLY_POOL_ENV = "RESEARCH_SWARM_WEEKLY_POOL_TOKENS"
SIZING_WIDTHS = (4, 8, 16, 32, 64, 128)

# Labeled 2026-09-07 archive table. Used only when sealed history is absent.
# Not a live measurement and not a silent stand-in for one.
HISTORICAL_FALLBACK_MEASURED_ON = "2026-09-07"
HISTORICAL_PER_LENS_MEDIAN = {
    "PANEL": 990_000,
    "SINGLE": 990_000,
    "BATCH": 200_000,
    "BATCHES": 200_000,
    "AUTO": 990_000,
}

USAGE_BUDGET_EXCEEDED = "USAGE_BUDGET_EXCEEDED"
USAGE_BUDGET_EXHAUSTED = "USAGE_BUDGET_EXHAUSTED"
USAGE_UNOBSERVED = "USAGE_UNOBSERVED"
USAGE_ESTIMATE_ROSTER_REQUIRED = "USAGE_ESTIMATE_ROSTER_REQUIRED"
HOST_COST_UNMEASURED = "HOST_COST_UNMEASURED"


def weekly_pool_tokens(env: Mapping[str, str] | None = None) -> int:
    import os

    source = env if env is not None else os.environ
    raw = str(source.get(WEEKLY_POOL_ENV, "")).strip()
    if not raw:
        return DEFAULT_WEEKLY_POOL_TOKENS
    try:
        value = int(raw)
    except ValueError as exc:
        raise IntakeError(
            f"{WEEKLY_POOL_ENV} must be a positive integer",
            code="INVALID_WEEKLY_POOL",
        ) from exc
    if value < 1:
        raise IntakeError(
            f"{WEEKLY_POOL_ENV} must be a positive integer",
            code="INVALID_WEEKLY_POOL",
        )
    return value


def normalize_usage_budget(value: Any) -> dict[str, Any]:
    """Seal a usage_budget object. Omitted means the documented 50M default."""

    if value is None:
        return {
            "max_total_tokens": DEFAULT_USAGE_CEILING_TOKENS,
            "acknowledge_over_estimate": False,
            "ceiling_source": "default",
        }
    if not isinstance(value, Mapping):
        raise IntakeError("usage_budget must be an object")
    allowed = {"max_total_tokens", "acknowledge_over_estimate", "ceiling_source"}
    unknown = set(value) - allowed
    if unknown:
        raise IntakeError(unsupported_fields_message("usage_budget", unknown, allowed))
    if "max_total_tokens" not in value:
        raise IntakeError(
            "usage_budget.max_total_tokens is required when usage_budget is present; "
            "omit the block to use the documented 50M default"
        )
    raw = value.get("max_total_tokens")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise IntakeError("usage_budget.max_total_tokens must be a positive integer")
    ack = value.get("acknowledge_over_estimate", False)
    if not isinstance(ack, bool):
        raise IntakeError("usage_budget.acknowledge_over_estimate must be a boolean")
    source = value.get("ceiling_source")
    if source is not None and source not in {"default", "explicit"}:
        raise IntakeError("usage_budget.ceiling_source must be 'default' or 'explicit'")
    # A sealed default round-trips as the same default. A caller who sets
    # max_total_tokens without this marker made a conscious explicit choice,
    # even if the number equals the documented default.
    if source == "default" and raw == DEFAULT_USAGE_CEILING_TOKENS:
        sealed_source = "default"
    else:
        sealed_source = "explicit"
    return {
        "max_total_tokens": raw,
        "acknowledge_over_estimate": ack,
        "ceiling_source": sealed_source,
    }


def _explicit_parent_ceiling(parent_request: Mapping[str, Any] | None) -> int | None:
    if not isinstance(parent_request, Mapping):
        return None
    budget = parent_request.get("usage_budget")
    if not isinstance(budget, Mapping):
        return None
    if budget.get("ceiling_source") != "explicit":
        return None
    raw = budget.get("max_total_tokens")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def inherit_parent_explicit_ceiling(
    request: Mapping[str, Any],
    parent_request: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    """Copy the parent's full explicit ceiling when the caller omitted one.

    The sealed budget is per run, so the continuation receives the parent's
    ``max_total_tokens`` and does not subtract tokens the parent already spent.
    ``acknowledge_over_estimate`` is not copied. A ``usage_budget`` already
    present on ``request`` is the caller's ceiling and is left unchanged.
    The sealed ``ceiling_source`` stays ``explicit`` (the schema enum has no
    separate inherited value).
    """

    updated = dict(request)
    if isinstance(updated.get("usage_budget"), Mapping):
        return updated, False
    parent_max = _explicit_parent_ceiling(parent_request)
    if parent_max is None:
        return updated, False
    updated["usage_budget"] = {"max_total_tokens": parent_max}
    return updated, True


def continuation_ceiling_notice(
    *,
    sealed_budget: Mapping[str, Any],
    parent_request: Mapping[str, Any] | None,
    inherited: bool,
) -> dict[str, Any]:
    """Describe whether the continuation carried the parent's explicit ceiling."""

    parent_budget: Mapping[str, Any] = {}
    if isinstance(parent_request, Mapping):
        raw_parent = parent_request.get("usage_budget")
        if isinstance(raw_parent, Mapping):
            parent_budget = raw_parent
    parent_source = parent_budget.get("ceiling_source")
    parent_max = parent_budget.get("max_total_tokens")
    readable = _explicit_parent_ceiling(parent_request) is not None
    child_max = sealed_budget.get("max_total_tokens")
    child_source = sealed_budget.get("ceiling_source")
    if inherited:
        applied = "inherited"
    elif child_source == "default":
        applied = "default"
    else:
        applied = "explicit"
    warning = None
    if parent_source == "explicit" and not readable:
        warning = (
            "the parent run's explicit usage ceiling could not be read; "
            f"this continuation uses {child_max} tokens (ceiling_source={child_source})"
        )
    elif readable and not inherited and child_max != parent_max:
        warning = (
            f"the parent run's explicit usage ceiling of {parent_max} tokens "
            "was not carried over; "
            f"this continuation uses {child_max} tokens (ceiling_source={child_source})"
        )
    return {
        "applied": applied,
        "max_total_tokens": child_max,
        "ceiling_source": child_source,
        "parent_ceiling_source": parent_source if isinstance(parent_source, str) else None,
        "parent_max_total_tokens": (
            parent_max
            if isinstance(parent_max, int) and not isinstance(parent_max, bool)
            else None
        ),
        "warning": warning,
    }


def recommended_width(max_total_tokens: int) -> int:
    """Documented sizing rule mapped to a width, never a runtime roster default."""

    if max_total_tokens >= EXPLICIT_128_MIN_TOKENS:
        return 128
    if max_total_tokens >= 86_000_000:
        return 64
    if max_total_tokens >= 40_000_000:
        return 32
    if max_total_tokens >= 20_000_000:
        return 16
    if max_total_tokens >= 8_000_000:
        return 8
    return 4


def roster_member_count(roster: Mapping[str, Any] | None) -> int:
    if not isinstance(roster, Mapping):
        return 0
    members = roster.get("members")
    if not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
        return 0
    return len(members)


def nearest_sizing_width(member_count: int) -> int:
    if member_count <= 0:
        return 4
    for width in SIZING_WIDTHS:
        if member_count <= width:
            return width
    return 128


def reject_width_without_explicit_ceiling(
    member_count: int, budget: Mapping[str, Any]
) -> None:
    """128 members require an explicit ceiling of at least 200M."""

    if member_count < 128:
        return
    if (
        budget.get("ceiling_source") == "explicit"
        and int(budget["max_total_tokens"]) >= EXPLICIT_128_MIN_TOKENS
    ):
        return
    raise IntakeError(
        "a 128-member roster requires usage_budget.max_total_tokens of at least "
        f"{EXPLICIT_128_MIN_TOKENS} (sizing rule measured 2026-09-07); "
        "omit this width or set the field explicitly",
        code=USAGE_BUDGET_EXCEEDED,
    )


def _median(values: Sequence[int]) -> int:
    ordered = sorted(int(item) for item in values)
    if not ordered:
        return 0
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _mode_key(mode: str) -> str:
    text = str(mode or "AUTO").upper()
    if text == "BATCH":
        return "BATCHES"
    return text


def estimate_usage(
    *,
    request: Mapping[str, Any],
    roster: Mapping[str, Any] | None,
    samples: Sequence[Mapping[str, Any]] | None = None,
    weekly_pool: int | None = None,
) -> dict[str, Any]:
    """Project token use from sealed samples. No provider call.

    ``samples`` must already be filtered to sealed, digest-matched history.
    When none match, the 2026-09-07 table is used and labeled as absent history.
    """

    if roster is None:
        raise IntakeError(
            "estimate requires an explicit roster; width is not defaulted to 16",
            code=USAGE_ESTIMATE_ROSTER_REQUIRED,
        )
    budget = request.get("usage_budget")
    if not isinstance(budget, Mapping):
        budget = normalize_usage_budget(None)
    member_count = roster_member_count(roster)
    mode = _mode_key(str(request.get("mode", "AUTO")))
    pool = weekly_pool if weekly_pool is not None else weekly_pool_tokens()
    mode_rows: list[tuple[int, int]] = []
    for row in samples or ():
        if not isinstance(row, Mapping) or row.get("sealed") is not True:
            continue
        if _mode_key(str(row.get("mode", ""))) != mode:
            continue
        sample_width = int(row.get("width") or 0)
        tokens = row.get("total_tokens")
        if sample_width < 1:
            continue
        if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0:
            mode_rows.append((sample_width, tokens))
    matched: list[tuple[int, int]] = []
    width = member_count if member_count > 0 else nearest_sizing_width(member_count)
    if mode_rows:
        nearest = min(
            (abs(sample_width - member_count), sample_width)
            for sample_width, _ in mode_rows
        )[1]
        matched = [row for row in mode_rows if row[0] == nearest]
        width = nearest
    if matched:
        per_lens_values = [max(1, tokens // max(sample_width, 1)) for sample_width, tokens in matched]
        history = "sealed"
        measured_on = None
        per_lens = {
            "n": len(per_lens_values),
            "min": min(per_lens_values),
            "median": _median(per_lens_values),
            "max": max(per_lens_values),
        }
    else:
        history = "absent"
        measured_on = HISTORICAL_FALLBACK_MEASURED_ON
        median = HISTORICAL_PER_LENS_MEDIAN.get(mode, HISTORICAL_PER_LENS_MEDIAN["PANEL"])
        per_lens = {"n": 0, "min": median, "median": median, "max": median}
        width = nearest_sizing_width(member_count)
    retry_allowance = int(per_lens["median"])
    projected_total = int(per_lens["median"]) * max(member_count, 1) + retry_allowance
    potential_ids: list[str] = []
    potential_count: int | None = 0
    if "search_plan" in request:
        from .search_plan import normalize_search_plan, resolve_search_plan
        declared = normalize_search_plan(request["search_plan"])
        members = list(roster.get("members") or [])
        if members and all(row.get("member_id") for row in members):
            resolved = resolve_search_plan(request, roster)["resolved"]
            potential_ids = sorted(mid for mid, row in resolved.items()
                                   if row.get("effective") in {"x_first", "parallel"})
            potential_count = len(potential_ids)
        elif request.get("retrieval") != "none" and str(roster.get("topology") or mode) not in {"BATCH", "BATCHES"}:
            # Width-only estimates do not fabricate the absent public member IDs.
            if declared["members"] and any(value in {"x_first", "parallel"}
                    for value in (declared["default"], *declared["members"].values())):
                potential_count = None
            else:
                potential_count = max(member_count, 1) if declared["default"] in {"x_first", "parallel"} else 0
    incomplete = potential_count is None or potential_count > 0
    ceiling = int(budget["max_total_tokens"])
    exceeds = projected_total > ceiling
    return {
        "mode": mode,
        "member_count": member_count,
        "nearest_width": width,
        "per_lens": per_lens,
        "projected_total": None if incomplete else projected_total,
        "known_projection_tokens": projected_total,
        "projection_scope": "discovery_plus_shared_retry_allowance",
        "projection_complete": not incomplete,
        "host_cost_unmeasured": incomplete,
        "host_estimated_tokens": None if incomplete else 0,
        "budget_sufficiency": "unknown" if incomplete else "insufficient" if exceeds else "within_known_projection",
        "host_followup": {"potential_member_ids": potential_ids, "target_count": None, "chunk_count": None},
        "potential_host_member_count": potential_count,
        "retry_allowance": retry_allowance,
        "ceiling": ceiling,
        "weekly_pool": pool,
        "weekly_share": None if incomplete else projected_total / pool if pool else 0.0,
        "known_projection_weekly_share": projected_total / pool if pool else 0.0,
        "recommended_width": recommended_width(ceiling),
        "acknowledge_over_estimate": bool(budget.get("acknowledge_over_estimate")),
        "exceeds_ceiling": exceeds,
        "history": history,
        "measured_on": measured_on,
    }


def collect_sealed_usage_samples(catalog: Any, owner_id: str, client_id: str) -> list[dict[str, Any]]:
    """Read COMPLETED runs against the catalog-anchored seal, not mutable SQLite.

    Uses ``Catalog._recorded_seal_digest`` (column, else ``result.seal``) and
    ``read_path_against_recorded_seal`` so drifted receipt bytes that only
    match ``artifacts.sha256`` are skipped. Does not call ``verify_run``.
    """

    import json

    from .archive import ArchiveError, read_path_against_recorded_seal
    from .catalog import Catalog

    samples: list[dict[str, Any]] = []
    try:
        records = catalog.list_runs(owner_id=owner_id, client_id=client_id, limit=1000)
    except Exception:
        return samples
    for record in records:
        state = getattr(record, "state", None)
        state_value = getattr(state, "value", state)
        if str(state_value) != "COMPLETED":
            continue
        digest = Catalog._recorded_seal_digest(record)
        if not isinstance(digest, str) or not digest:
            continue
        try:
            archive = catalog.archive(record.run_id)
            receipt = json.loads(
                read_path_against_recorded_seal(
                    archive, "final/run-receipt.v1.json", digest
                )
            )
        except (ArchiveError, OSError, json.JSONDecodeError, UnicodeError):
            continue
        mode = None
        mode_source = "receipt"
        try:
            request_doc = json.loads(
                read_path_against_recorded_seal(archive, "request.v1.json", digest)
            )
            if isinstance(request_doc, Mapping):
                mode = request_doc.get("mode")
                mode_source = "anchored_request"
        except (ArchiveError, OSError, json.JSONDecodeError, UnicodeError):
            mode_source = "catalog_index_unverified"
            request_doc = record.request if isinstance(record.request, Mapping) else {}
            mode = request_doc.get("mode") if isinstance(request_doc, Mapping) else None
        rows = receipt.get("provider_receipts") or []
        followup = receipt.get("web_followup")
        if isinstance(followup, Mapping):
            discovery = ((followup.get("metrics") or {}).get("run") or {}).get("phases", {}).get("discovery") or {}
            tokens = discovery.get("total_tokens")
            if not isinstance(tokens, int) or isinstance(tokens, bool):
                continue
            # A full-run host total is never silently relabeled discovery history.
            rows = [{"total_tokens": tokens}]
        known: list[int] = []
        missing = False
        if isinstance(rows, list) and rows:
            for row in rows:
                if not isinstance(row, Mapping):
                    missing = True
                    continue
                tokens = row.get("total_tokens")
                if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0:
                    known.append(tokens)
                else:
                    missing = True
        if missing or not known:
            # Partial usage is not an exact total; skip rather than under-count.
            continue
        total = sum(known)
        members = receipt.get("roster_members") or []
        width = len(members) if isinstance(members, list) and members else 0
        if width < 1:
            continue
        samples.append(
            {
                "mode": mode or "AUTO",
                "mode_source": mode_source,
                "width": width,
                "total_tokens": total,
                "sealed": True,
                "run_id": record.run_id,
            }
        )
    return samples


def refuse_cells_exceeding_remaining_tokens(
    *,
    remaining: int | None,
    estimates: Sequence[Mapping[str, Any]],
) -> None:
    from .campaign_policy import (
        CAMPAIGN_TOKEN_CEILING_EXCEEDED,
        CampaignReservationError,
    )

    left = int(remaining) if remaining is not None else None
    for row in estimates:
        name = str(row.get("cell_slot") or row.get("stage_id") or "cell")
        if row.get("projection_complete") is False or row.get("host_cost_unmeasured") is True or row.get("projected_total") is None:
            raise CampaignReservationError(HOST_COST_UNMEASURED,
                f"{name} has no complete token projection: host follow-up cost is unmeasured; no reservation was made")
        projected = int(row.get("projected_total") or 0)
        if left is None:
            continue
        if projected > left:
            raise CampaignReservationError(
                CAMPAIGN_TOKEN_CEILING_EXCEEDED,
                f"{name} estimate {projected} exceeds remaining campaign tokens {left}",
            )
        left -= projected
