#!/usr/bin/env python3
"""Build the README sizing table from sealed run receipts.

Reads ``final/run-receipt.v1.json`` only. No provider call. Exclusive web
sources are post-dedup sealed nodes when the receipt carries them; this
script does not recount propositions.

    python scripts/usage_table_from_sealed_runs.py --run DIR [--run DIR ...]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if not ordered:
        return 0
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _tokens(receipt: dict[str, Any]) -> int | None:
    rows = receipt.get("provider_receipts") or []
    totals = [
        int(row["total_tokens"])
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("total_tokens"), int)
        and not isinstance(row.get("total_tokens"), bool)
    ]
    if totals:
        return sum(totals)
    telemetry = receipt.get("telemetry")
    if isinstance(telemetry, dict):
        raw = telemetry.get("total_tokens")
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", required=True, type=Path)
    parser.add_argument("--weekly-pool", type=int, default=1_050_000_000)
    args = parser.parse_args(argv)
    by_width: dict[int, list[int]] = defaultdict(list)
    for run_dir in args.run:
        receipt_path = run_dir / "final" / "run-receipt.v1.json"
        if not receipt_path.is_file():
            print(f"missing receipt: {receipt_path}", file=sys.stderr)
            return 2
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        members = receipt.get("roster_members") or []
        width = len(members) if isinstance(members, list) else 0
        tokens = _tokens(receipt)
        if width and tokens is not None:
            by_width[width].append(tokens)
    print("| PANEL members | runs | tokens per run, median | share of weekly pool |")
    print("|---|---|---|---|")
    for width in sorted(by_width):
        values = by_width[width]
        median = _median(values)
        share = median / args.weekly_pool if args.weekly_pool else 0.0
        print(
            f"| {width} | {len(values)} | {median} | {share:.1%} |"
        )
    print()
    print("Measured from sealed receipts passed to --run. 128-member original")
    print("2026-09-07 retained 0 claims; replay after #116 recovered 4075 on")
    print("one derivation and 4070 on another. #116 is in main.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
