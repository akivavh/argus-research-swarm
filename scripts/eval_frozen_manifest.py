#!/usr/bin/env python3
"""Offline evaluation of a frozen sealed-run manifest.

Replays each listed archive with ``scripts.replay_sealed_run`` and diffs the
metric vector against the baseline recorded in the manifest. No provider call.
Does not write into sealed trees.

Exit codes: 0 improved, 1 unchanged, 2 regressed, 3 not_measured.

    python scripts/eval_frozen_manifest.py \\
        --manifest scripts/data/eval_manifest.v1.json \\
        --runs-dir %LOCALAPPDATA%/ResearchSwarm/runs \\
        --out %TEMP%/argus-eval-out
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from research_swarm.eval_gate import (
    SCHEMA,
    evaluate_reports,
    load_manifest,
    metrics_from_replay_dir,
)
from research_swarm.engine_identity import capture_engine_identity


MeasureFn = Callable[[dict[str, Any]], dict[str, Any] | None]


def _run_dir(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / run_id


def _default_measure(entry: dict[str, Any], *, runs_dir: Path, out_root: Path) -> dict[str, Any] | None:
    from scripts.replay_sealed_run import replay_sealed_run

    run_id = str(entry["run_id"])
    run_dir = _run_dir(runs_dir, run_id)
    if not run_dir.is_dir():
        return None
    dest = out_root / run_id
    dest.mkdir(parents=True, exist_ok=True)
    try:
        replay_sealed_run(
            run_dir,
            out_dir=dest,
            recorded_seal_sha256=str(entry["recorded_seal_sha256"]),
        )
    except Exception:
        return None
    return metrics_from_replay_dir(dest)


def evaluate(
    manifest_path: Path,
    *,
    runs_dir: Path,
    out_root: Path,
    measure_fn: MeasureFn | None = None,
) -> dict[str, Any]:
    payload = load_manifest(manifest_path)
    rows: list[dict[str, Any]] = []
    for entry in payload["runs"]:
        if not isinstance(entry, Mapping):
            rows.append({"run_id": "", "current": None, "baseline": None, "equivalent": True})
            continue
        item = dict(entry)
        current = (measure_fn or (lambda row: _default_measure(row, runs_dir=runs_dir, out_root=out_root)))(item)
        rows.append(
            {
                "run_id": item.get("run_id"),
                "width": item.get("width"),
                "current": current,
                "baseline": item.get("baseline"),
                "equivalent": True,
            }
        )
    report = evaluate_reports(rows)
    identity = capture_engine_identity()
    report["schema"] = SCHEMA
    report["manifest"] = str(manifest_path)
    report["manifest_engine_commit"] = payload.get("engine_commit")
    report["measured_engine"] = {
        "commit": identity.get("commit"),
        "distribution_tree_sha256": identity.get("distribution_tree_sha256"),
        "dirty": identity.get("dirty"),
        "source": identity.get("source"),
        "package_version": identity.get("package_version"),
    }
    return report


def main(
    argv: list[str] | None = None,
    *,
    measure_fn: MeasureFn | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=Path(os.environ.get("LOCALAPPDATA", "")) / "ResearchSwarm" / "runs",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    report = evaluate(
        args.manifest,
        runs_dir=args.runs_dir,
        out_root=args.out,
        measure_fn=measure_fn,
    )
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
