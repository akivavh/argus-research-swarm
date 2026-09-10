#!/usr/bin/env python3
"""Regenerate the #138 sizing tables from sealed run bytes.

Reads only inventoried files against a digest recorded *outside* the copy.
No provider call. Exclusive web sources use ``discovered_by`` via
``scripts.replay_sealed_run.measure_sources_and_claims`` (unknown attribution
is not exclusive). Partial usage is
named incomplete and is not summed as if it were exact.

    python scripts/usage_table_from_sealed_runs.py \\
        --run DIR --recorded-seal HEX [--run DIR --recorded-seal HEX ...]
    python scripts/usage_table_from_sealed_runs.py \\
        --manifest scripts/data/issue138_usage_ids.json \\
        --runs-dir %LOCALAPPDATA%/ResearchSwarm/runs
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from research_swarm.archive import (
    RunArchive,
    anchored_seal_inventory,
    read_inventoried_bytes,
)
from research_swarm.controller import ControllerResult
from research_swarm.models import ArchiveError
from research_swarm.usage_budget import DEFAULT_WEEKLY_POOL_TOKENS
from scripts.replay_sealed_run import measure_sources_and_claims

CORPUS_WIDTHS = (4, 8, 16, 32, 64, 128)
RECEIPT_RELATIVE = "final/run-receipt.v1.json"
RECORD_RELATIVE = "final/research-record.v1.json"
ROSTER_RELATIVE = "roster.v1.json"


class UsageTableError(RuntimeError):
    pass


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    if not ordered:
        return 0
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _p75(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[int(round(0.75 * (len(ordered) - 1)))]


def _fmt_millions(tokens: int) -> str:
    return f"{tokens / 1_000_000:.1f} M"


def _fmt_share(share: float) -> str:
    return f"{share * 100:.1f} %"


def _archive_for_run_dir(run_dir: Path) -> RunArchive:
    run_dir = run_dir.expanduser().resolve()
    seal_path = run_dir / "seal-manifest.v1.json"
    if not seal_path.is_file():
        raise UsageTableError(f"unsealed run directory (no seal-manifest): {run_dir}")
    if run_dir.parent.name != "runs":
        raise UsageTableError(
            f"run directory must be <archive>/runs/<run_id> so the recorded seal can bind: {run_dir}"
        )
    return RunArchive(run_dir.parent.parent, run_dir.name)


def _read_json(
    archive: RunArchive,
    relative: str,
    inventory: dict[str, Any],
) -> Any:
    raw = read_inventoried_bytes(archive, relative, inventory)
    return json.loads(raw.decode("utf-8"))


def _receipt_tokens(receipt: dict[str, Any]) -> tuple[int | None, int, int]:
    rows = receipt.get("provider_receipts") or []
    if not isinstance(rows, list):
        return None, 0, 0
    totals: list[int] = []
    missing = 0
    for row in rows:
        if not isinstance(row, dict):
            missing += 1
            continue
        raw = row.get("total_tokens")
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            totals.append(raw)
        else:
            missing += 1
    if not totals:
        return None, missing, len(rows)
    return sum(totals), missing, len(rows)


def _stdout_stats(
    archive: RunArchive, inventory: dict[str, Any]
) -> dict[str, Any]:
    relatives = [
        path
        for path in inventory
        if path.startswith("provider/")
        and path.endswith(".json")
        and Path(path).name.startswith("stdout")
    ]
    totals: list[int] = []
    cache_reads: list[int] = []
    missing = 0
    for relative in relatives:
        try:
            payload = _read_json(archive, relative, inventory)
        except (ArchiveError, json.JSONDecodeError, UnicodeDecodeError):
            missing += 1
            continue
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if not isinstance(usage, dict):
            missing += 1
            continue
        total = usage.get("total_tokens")
        cache = usage.get("cache_read_input_tokens")
        if not isinstance(total, int) or isinstance(total, bool) or total < 0:
            missing += 1
            continue
        totals.append(total)
        if isinstance(cache, int) and not isinstance(cache, bool) and cache >= 0:
            cache_reads.append(cache)
    sum_total = sum(totals)
    sum_cache = sum(cache_reads)
    return {
        "n_files": len(relatives),
        "n_with_usage": len(totals),
        "missing": missing,
        "sum_total": sum_total if totals else None,
        "sum_cache_read": sum_cache,
        "per_attempt": totals,
        "cache_share": (sum_cache / sum_total) if sum_total else None,
    }


def _width(receipt: dict[str, Any], roster: dict[str, Any] | None) -> int:
    members = receipt.get("roster_members")
    if isinstance(members, list) and members:
        return len(members)
    if isinstance(roster, dict):
        members = roster.get("members")
        if isinstance(members, list):
            return len(members)
    return 0


def _topology(roster: dict[str, Any] | None) -> str:
    if isinstance(roster, dict) and isinstance(roster.get("topology"), str):
        return roster["topology"]
    return ""


def _claims(record: dict[str, Any]) -> tuple[int, int, bool]:
    emitted = record.get("claims")
    n_emitted = len(emitted) if isinstance(emitted, list) else 0
    synthesis = record.get("synthesis")
    retained = 0
    if isinstance(synthesis, dict):
        rows = synthesis.get("claims")
        if isinstance(rows, list):
            retained = len(rows)
    contract = record.get("contract_emitted") is True
    return n_emitted, retained, contract


def _exclusive_web(record: dict[str, Any]) -> int:
    request = record.get("request") if isinstance(record.get("request"), dict) else {}
    result = ControllerResult(
        run_id=str(record.get("run_id") or ""),
        request=request,
        sources=list(record.get("sources") or [])
        if isinstance(record.get("sources"), list)
        else [],
        claims=list(record.get("claims") or [])
        if isinstance(record.get("claims"), list)
        else [],
        evidence=list(record.get("evidence") or [])
        if isinstance(record.get("evidence"), list)
        else [],
        followups=list(record.get("followups") or [])
        if isinstance(record.get("followups"), list)
        else [],
        failed_branches=list(record.get("failed_branches") or [])
        if isinstance(record.get("failed_branches"), list)
        else [],
        coverage_manifest=dict(record.get("coverage_manifest") or {})
        if isinstance(record.get("coverage_manifest"), dict)
        else {},
    )
    _, retained, _ = _claims(record)
    metrics = measure_sources_and_claims(result, synthesis_claims=retained)
    return int(metrics["n_web_exclusive"])


def load_sealed_run(
    run_dir: Path, recorded_seal: str, *, include_claims: bool = False
) -> dict[str, Any]:
    if not isinstance(recorded_seal, str) or not recorded_seal.strip():
        raise UsageTableError("recorded seal digest is required")
    archive = _archive_for_run_dir(run_dir)
    inventory = anchored_seal_inventory(archive, recorded_seal.strip())
    receipt = _read_json(archive, RECEIPT_RELATIVE, inventory)
    if not isinstance(receipt, dict):
        raise UsageTableError(f"{RECEIPT_RELATIVE} is not an object")
    record: dict[str, Any] = {}
    if include_claims and RECORD_RELATIVE in inventory:
        loaded = _read_json(archive, RECORD_RELATIVE, inventory)
        if isinstance(loaded, dict):
            record = loaded
    roster = None
    if ROSTER_RELATIVE in inventory:
        loaded = _read_json(archive, ROSTER_RELATIVE, inventory)
        if isinstance(loaded, dict):
            roster = loaded
    stdout = _stdout_stats(archive, inventory)
    receipt_total, receipt_missing, receipt_n = _receipt_tokens(receipt)
    stdout_total = stdout["sum_total"]
    incomplete_reasons: list[str] = []
    tokens: int | None
    token_source: str
    if isinstance(stdout_total, int) and stdout["missing"] == 0 and stdout["n_files"]:
        tokens = stdout_total
        token_source = "stdout"
    elif isinstance(stdout_total, int) and stdout["n_with_usage"]:
        tokens = None
        token_source = "stdout-partial"
        incomplete_reasons.append("incomplete stdout usage")
    elif receipt_total is not None and receipt_missing == 0:
        tokens = receipt_total
        token_source = "receipt"
        if not stdout["n_files"]:
            incomplete_reasons.append("missing stdout; tokens from receipt")
    else:
        tokens = None
        token_source = "missing"
        incomplete_reasons.append("missing usage")
    emitted, retained, contract = _claims(record) if record else (0, 0, False)
    exclusive = _exclusive_web(record) if record else 0
    engine = receipt.get("engine") if isinstance(receipt.get("engine"), dict) else {}
    return {
        "run_id": archive.run_id,
        "width": _width(receipt, roster),
        "topology": _topology(roster),
        "tokens": tokens,
        "token_source": token_source,
        "incomplete": bool(incomplete_reasons),
        "incomplete_reasons": incomplete_reasons,
        "emitted_claims": emitted,
        "retained_claims": retained,
        "contract_emitted": contract,
        "exclusive_web_sources": exclusive,
        "stdout": stdout,
        "engine_commit": engine.get("commit"),
        "engine_dirty": engine.get("dirty"),
        "recorded_seal": recorded_seal.strip(),
    }


def _pair_runs(runs: list[Path], seals: list[str], label: str) -> list[tuple[Path, str]]:
    if runs and not seals:
        raise UsageTableError(
            f"recorded seal digest is required for each {label} (unsigned receipts are refused)"
        )
    if len(runs) != len(seals):
        raise UsageTableError(
            f"{label} --run count ({len(runs)}) does not match recorded-seal count ({len(seals)})"
        )
    return list(zip(runs, seals, strict=True))


def _load_manifest(
    path: Path, runs_dir: Path | None, catalog_sqlite: Path | None
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise UsageTableError("manifest is not an object")
    root = runs_dir
    declared = payload.get("runs_dir")
    if root is None and isinstance(declared, str) and declared.strip():
        root = Path(declared)
    if root is None:
        raise UsageTableError("--runs-dir is required with --manifest")

    def resolve(entries: object) -> list[tuple[Path, str]]:
        if not isinstance(entries, list):
            return []
        resolved: list[tuple[Path, str]] = []
        for row in entries:
            if not isinstance(row, dict):
                continue
            run_id = str(row.get("run_id") or "")
            if not run_id:
                continue
            digest = row.get("recorded_seal_sha256")
            if not isinstance(digest, str) or not digest.strip():
                if catalog_sqlite is None:
                    raise UsageTableError(f"manifest row {run_id} has no recorded_seal_sha256")
                digest = _seal_from_catalog(catalog_sqlite, run_id)
            resolved.append((root / run_id, digest.strip()))
        return resolved

    return resolve(payload.get("corpus")), resolve(payload.get("same_question"))


def _seal_from_catalog(sqlite_path: Path, run_id: str) -> str:
    uri = f"file:{sqlite_path.expanduser().resolve().as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        row = connection.execute(
            "select seal_sha256, json_extract(result_json,'$.seal.seal_sha256') "
            "from runs where run_id=?",
            (run_id,),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise UsageTableError(f"catalog has no row for {run_id}")
    for value in row:
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise UsageTableError(f"catalog has no recorded seal for {run_id}")


def _safe_load(
    pairs: list[tuple[Path, str]], *, include_claims: bool
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for run_dir, digest in pairs:
        try:
            rows.append(load_sealed_run(run_dir, digest, include_claims=include_claims))
        except (UsageTableError, ArchiveError, OSError, json.JSONDecodeError) as exc:
            errors.append(f"{run_dir}: {exc}")
    return rows, errors


def render_corpus(rows: list[dict[str, Any]], weekly_pool: int) -> str:
    by_width: dict[int, list[int]] = defaultdict(list)
    per_attempt: list[int] = []
    cache_total = 0
    cache_volume = 0
    incomplete: list[str] = []
    skipped_topology: list[str] = []
    for row in rows:
        if row["width"] not in CORPUS_WIDTHS:
            continue
        if row["topology"] and row["topology"] != "PANEL":
            skipped_topology.append(f"{row['run_id']} topology={row['topology']}")
            continue
        if row["incomplete"] or row["tokens"] is None:
            reason = ", ".join(row["incomplete_reasons"]) or "missing usage"
            incomplete.append(f"{row['run_id']} width={row['width']}: {reason}")
            continue
        by_width[int(row["width"])].append(int(row["tokens"]))
        per_attempt.extend(row["stdout"].get("per_attempt") or [])
        stdout = row["stdout"]
        if stdout.get("sum_total"):
            cache_volume += int(stdout["sum_total"])
            cache_total += int(stdout.get("sum_cache_read") or 0)
    lines = [
        "| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |",
        "|---|---|---|---|---|",
    ]
    for width in CORPUS_WIDTHS:
        values = by_width.get(width) or []
        if not values:
            lines.append(f"| {width} | 0 | — | — | — |")
            continue
        median = _median(values)
        share = median / weekly_pool if weekly_pool else 0.0
        lines.append(
            f"| {width} | {len(values)} | {_fmt_millions(median)} | {_fmt_millions(max(values))} | {_fmt_share(share)} |"
        )
    lines.append("")
    if per_attempt:
        lines.append(
            "Per lens (stdout attempt/session): "
            f"min {_fmt_millions(min(per_attempt))}, "
            f"median {_fmt_millions(_median(per_attempt))}, "
            f"p75 {_fmt_millions(_p75(per_attempt))}, "
            f"max {_fmt_millions(max(per_attempt))} "
            f"(n={len(per_attempt)})."
        )
    else:
        lines.append("Per lens: no stdout usage in this sealed set (no stats invented).")
    if cache_volume:
        lines.append(
            f"Cache reads: {cache_total / cache_volume:.0%} of measured stdout volume "
            f"(n={cache_volume} tokens). Historical 2026-09-07 archive measurement: 69%."
        )
    else:
        lines.append(
            "Cache reads: not measured in this sealed set. Historical 2026-09-07 archive measurement: 69%."
        )
    lines.append(
        "Weekly pool default is 1.05 billion CLI-reported tokens (an equivalent, not a contract)."
    )
    if incomplete:
        lines.append("Incomplete coverage (not summed as exact):")
        lines.extend(f"- {item}" for item in incomplete)
    if skipped_topology:
        lines.append("Skipped non-PANEL rows:")
        lines.extend(f"- {item}" for item in skipped_topology)
    return "\n".join(lines)


def render_question_series(rows: list[dict[str, Any]], weekly_pool: int) -> str:
    lines = [
        "| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |",
        "|---|---|---|---|---|---|---|",
    ]
    incomplete: list[str] = []
    for row in sorted(rows, key=lambda item: (item["width"], item["run_id"])):
        if row["incomplete"] or row["tokens"] is None:
            reason = ", ".join(row["incomplete_reasons"]) or "missing usage"
            incomplete.append(f"{row['run_id']} width={row['width']}: {reason}")
            continue
        tokens = int(row["tokens"])
        share = tokens / weekly_pool if weekly_pool else 0.0
        tokens_m = tokens / 1_000_000
        retained = int(row["retained_claims"])
        exclusive = int(row["exclusive_web_sources"])
        claims_per_m = retained / tokens_m if tokens_m else 0.0
        sources_per_m = exclusive / tokens_m if tokens_m else 0.0
        origin = "original seal"
        if not row["contract_emitted"] and retained == 0:
            origin = "original seal; synthesis retained 0"
        lines.append(
            f"| {row['width']} | {_fmt_millions(tokens)} | {_fmt_share(share)} | "
            f"{retained} | {exclusive} | {claims_per_m:.1f} | {sources_per_m:.1f} |"
        )
        lines.append(
            f"  {row['run_id']} emitted {row['emitted_claims']} claims, "
            f"{origin}, engine {row['engine_commit'] or 'unknown'}, "
            f"token source {row['token_source']}."
        )
    if incomplete:
        lines.append("Incomplete coverage (not summed as exact):")
        lines.extend(f"- {item}" for item in incomplete)
    return "\n".join(lines)


def _historical_note() -> str:
    return """
Historical 2026-09-07 issue table (CLI stdout, cache included; not this regeneration):

| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |
|---|---|---|---|---|
| 4 | 31 | 2.5 M | 7.0 M | 0.2 % |
| 8 | 61 | 4.5 M | 10.3 M | 0.4 % |
| 16 | 9 | 8.6 M | 21.4 M | 0.8 % |
| 32 | 2 | 39.7 M | 40.5 M | 3.8 % |
| 64 | 2 | 85.7 M | 89.7 M | 8.2 % |
| 128 | 4 | 182.7 M | 189.1 M | 17.4 % |

Same-question #49 table as published 2026-09-07 (exclusive column was receipt web.exclusive, not post-dedup measure_sources_and_claims):

| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |
|---|---|---|---|---|---|---|
| 16 | 20 M | 2 % | 470 | 113 | 23 | 5.7 |
| 32 | 40 M | 4 % | 954 | 177 | 24 | 4.4 |
| 64 | 86 M | 8 % | 2 128 | 232 | 25 | 2.7 |
| 128 | 183 M | 17 % | 4 075 (0 retained, #116) | 341 | 22 | 1.9 |

128 original sealed record `rs_01M1PQ49DWKX93QMFKAW2DHCX2` (engine `f2952ad`, seal `8100cedb…`) has 4075 emitted claims and 0 synthesis retained, `contract_emitted: false`. A later derivation against the post-#116 compiler recovered 4075 on one replay and 4070 on the PR136 subset compile (`verify_artifacts=False`); those retentions are derivation, never the original seal. #116 is in main. Do not treat 4075 as current original retention.
""".strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", default=[], type=Path)
    parser.add_argument("--recorded-seal", action="append", default=[], dest="recorded_seals")
    parser.add_argument("--question-run", action="append", default=[], type=Path)
    parser.add_argument(
        "--question-recorded-seal",
        action="append",
        default=[],
        dest="question_seals",
    )
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--runs-dir", type=Path)
    parser.add_argument("--catalog-sqlite", type=Path)
    parser.add_argument("--weekly-pool", type=int, default=DEFAULT_WEEKLY_POOL_TOKENS)
    parser.add_argument(
        "--historical",
        action="store_true",
        help="Also print the dated 2026-09-07 issue tables (not regenerated).",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2

    try:
        corpus_pairs = _pair_runs(list(args.run), list(args.recorded_seals), "corpus")
        question_pairs = _pair_runs(
            list(args.question_run), list(args.question_seals), "question-series"
        )
        if args.manifest is not None:
            manifest_corpus, manifest_question = _load_manifest(
                args.manifest, args.runs_dir, args.catalog_sqlite
            )
            corpus_pairs.extend(manifest_corpus)
            question_pairs.extend(manifest_question)
        if not corpus_pairs and not question_pairs:
            raise UsageTableError("no sealed runs given (pass --run/--recorded-seal or --manifest)")
        if args.weekly_pool < 1:
            raise UsageTableError("--weekly-pool must be a positive integer")
        corpus_rows, corpus_errors = _safe_load(corpus_pairs, include_claims=False)
        question_rows, question_errors = _safe_load(
            question_pairs, include_claims=True
        )
        errors = corpus_errors + question_errors
        if errors and not corpus_rows and not question_rows:
            print("\n".join(errors), file=sys.stderr)
            return 2
        if corpus_rows:
            print(render_corpus(corpus_rows, args.weekly_pool))
            print()
        if question_rows:
            print("Same question (#49 design-laws audit), regenerated from sealed records:")
            print(render_question_series(question_rows, args.weekly_pool))
            print()
        if errors:
            print("Load errors (those rows omitted):", file=sys.stderr)
            print("\n".join(errors), file=sys.stderr)
            return 2
        if args.historical:
            print(_historical_note())
        return 0
    except UsageTableError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
