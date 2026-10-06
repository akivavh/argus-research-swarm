"""Derived context_budget for run receipts and the intake share warning.

Attached-material tokens are estimated from host-projected canonical bytes
(``canonical_bytes/3``). Seed pages fetched at runtime are already counted in
tool usage and are not added here. Lens input-token min/median/max come from
``provider/attempt-*/stdout*.json`` envelopes, not from capability counters.

``warn_threshold`` is sealed on research-request.v1; start and the receipt both
read that stored value. The CLI env is only a default when constructing a
request from flags.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .local_sources import GROK_46_INPUT_BUDGET_TOKENS, LOCAL_SOURCE_BUNDLE_PATH
from .models import IntakeError, unsupported_fields_message


CONTEXT_BUDGET_SCHEMA = "context-budget.v1"
ESTIMATOR = "canonical_bytes/3"
ESTIMATOR_BYTES_PER_TOKEN = 3
DEFAULT_WARN_THRESHOLD = 0.25
WARN_THRESHOLD_ENV = "RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD"
WARN_THRESHOLD_FIELD = "context_budget.warn_threshold"
WARNING_HINT = "Split the material by lens (focus) or trim it."
REQUEST_RELATIVE = "request.v1.json"


def parse_warn_threshold(
    value: Any, *, field: str = WARN_THRESHOLD_FIELD
) -> float:
    raw = value
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except (TypeError, ValueError):
            raise IntakeError(
                f"{field} must be between 0 and 1 inclusive; got {raw!r}"
            ) from None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IntakeError(
            f"{field} must be between 0 and 1 inclusive; got {raw!r}"
        )
    parsed = float(value)
    if parsed != parsed or parsed < 0.0 or parsed > 1.0:
        raise IntakeError(
            f"{field} must be between 0 and 1 inclusive; got {raw!r}"
        )
    return parsed


def normalize_context_budget(value: Any) -> dict[str, float]:
    if value is None:
        return {"warn_threshold": DEFAULT_WARN_THRESHOLD}
    if not isinstance(value, Mapping):
        raise IntakeError("context_budget must be an object")
    unknown = set(value) - {"warn_threshold"}
    if unknown:
        raise IntakeError(
            unsupported_fields_message("context_budget", unknown, {"warn_threshold"})
        )
    if "warn_threshold" not in value:
        return {"warn_threshold": DEFAULT_WARN_THRESHOLD}
    return {"warn_threshold": parse_warn_threshold(value.get("warn_threshold"))}


def sealed_warn_threshold(run_root: Path | None) -> float:
    """Read the threshold frozen on request.v1.json; default 0.25 if absent."""

    if run_root is None:
        return DEFAULT_WARN_THRESHOLD
    path = Path(run_root) / REQUEST_RELATIVE
    if not path.is_file():
        return DEFAULT_WARN_THRESHOLD
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return DEFAULT_WARN_THRESHOLD
    if not isinstance(payload, Mapping):
        return DEFAULT_WARN_THRESHOLD
    block = payload.get("context_budget")
    if not isinstance(block, Mapping) or "warn_threshold" not in block:
        return DEFAULT_WARN_THRESHOLD
    raw = block.get("warn_threshold")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return DEFAULT_WARN_THRESHOLD
    parsed = float(raw)
    if parsed != parsed or parsed < 0.0 or parsed > 1.0:
        return DEFAULT_WARN_THRESHOLD
    return parsed


def estimate_tokens(canonical_bytes: int) -> int:
    if canonical_bytes <= 0:
        return 0
    return int(canonical_bytes) // ESTIMATOR_BYTES_PER_TOKEN


def _share(tokens: int, budget: int) -> float:
    if budget <= 0 or tokens <= 0:
        return 0.0
    return tokens / budget


def _warning_text(share: float) -> str:
    return (
        f"Attached material is estimated at {share:.0%} of the per-lens input budget. "
        f"{WARNING_HINT}"
    )


def attached_material_from_archive(run_root: Path | None) -> dict[str, int]:
    empty = {"canonical_bytes": 0, "estimated_tokens": 0, "source_count": 0}
    if run_root is None:
        return empty
    path = Path(run_root) / LOCAL_SOURCE_BUNDLE_PATH
    if not path.is_file():
        return empty
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return empty
    rows = payload.get("sources") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        return empty
    total = 0
    count = 0
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            total += int(row.get("canonical_byte_count") or 0)
        except (TypeError, ValueError):
            continue
        count += 1
    if total < 0:
        total = 0
    return {
        "canonical_bytes": total,
        "estimated_tokens": estimate_tokens(total),
        "source_count": count,
    }


def _input_tokens_from_envelope(raw: str) -> int | None:
    try:
        document = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, Mapping):
        return None
    usage = document.get("usage")
    if not isinstance(usage, Mapping):
        return None
    value = usage.get("input_tokens")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0:
        return int(value)
    return None


def lens_input_tokens_from_envelopes(run_root: Path | None) -> dict[str, int]:
    if run_root is None:
        return {"n": 0}
    provider = Path(run_root) / "provider"
    if not provider.is_dir():
        return {"n": 0}
    values: list[int] = []
    for path in sorted(provider.glob("*/stdout*.json")):
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        tokens = _input_tokens_from_envelope(raw)
        if tokens is None:
            continue
        values.append(tokens)
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        median = ordered[mid]
    else:
        median = (ordered[mid - 1] + ordered[mid]) // 2
    return {"n": n, "min": ordered[0], "median": median, "max": ordered[-1]}


def _retained_claims(result: Mapping[str, Any] | None) -> int:
    if not isinstance(result, Mapping):
        return 0
    rows = result.get("claims")
    if not isinstance(rows, list):
        return 0
    return sum(1 for row in rows if isinstance(row, Mapping))


def derive_context_budget(
    *,
    run_root: Path | None,
    result: Mapping[str, Any] | None = None,
    include_runtime: bool = True,
) -> dict[str, Any]:
    """Build the receipt (or intake) block from the frozen local-source bundle."""

    attached = attached_material_from_archive(run_root)
    budget = GROK_46_INPUT_BUDGET_TOKENS
    share = _share(attached["estimated_tokens"], budget)
    threshold = sealed_warn_threshold(run_root)
    warned = attached["canonical_bytes"] > 0 and share >= threshold
    block: dict[str, Any] = {
        "schema_version": CONTEXT_BUDGET_SCHEMA,
        "estimator": ESTIMATOR,
        "per_lens_budget_tokens": budget,
        "attached_material": attached,
        "share_of_budget": share,
        "warn_threshold": threshold,
        "warned": warned,
    }
    if warned:
        block["warning"] = _warning_text(share)
    if include_runtime:
        block["lens_input_tokens"] = lens_input_tokens_from_envelopes(run_root)
        block["retained_claims"] = _retained_claims(result)
    return block


def intake_context_budget(run_root: Path | None) -> dict[str, Any]:
    """Share estimate printed at start/create; no envelope or claim fields yet."""

    return derive_context_budget(run_root=run_root, include_runtime=False)
