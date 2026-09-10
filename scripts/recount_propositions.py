#!/usr/bin/env python3
"""Recount sealed claims as propositions instead of per-lens observations.

Issue #125, offline measurement step: a sealed run stores one claim row per
lens observation, so two lenses asserting the same thing are two rows and a
128-lens panel repeating an assertion adds 128 rows. The width figures of #49
therefore count observations. This script groups those rows into propositions
under a deliberately conservative identity and reports, per run,
``observations``, ``unique_propositions``, ``contested_propositions`` and the
ratio observations/propositions.

Read-only: it opens the sealed archive for reading and writes nothing back.
No provider call and no import of the runtime merge; the rule below is
implemented here so the measurement can be read and audited on its own.

Proposition identity ``exact-text-scope.v1``
--------------------------------------------
Two observations are the same proposition only when both parts match exactly.

1. Normalised text. ``unicodedata.normalize("NFKC", text)``, then
   ``str.casefold()``, then every run of Unicode whitespace collapsed to a
   single space, then stripped. Nothing else: punctuation, accents, digits,
   word order and wording are preserved, so "Ancient Box." and "Ancient Box"
   stay two propositions and "rotacion" never merges with "rotación". An
   observation whose normalised text is empty is never merged with any other
   observation; its claim id enters the key so it stays alone.

2. Compatible scope, defined as an identical scope key
   ``(claim_type, temporal_scope, evidence_scopes)`` where ``evidence_scopes``
   is the sorted set of ``scope`` values on the evidence packets bound to that
   claim (``about_the_world`` vs ``about_source_content``). Each part is
   casefolded and stripped; an absent or blank value becomes the sentinel
   ``<absent>``, which is never compatible with a present value. A claim about
   the world and a claim about what a source says are different propositions
   even with identical text, and so are the same words scoped to different
   moments.

The rule is conservative by construction: in doubt, two propositions. It
therefore reports a lower bound on duplication -- the true number of unique
propositions can only be smaller, never larger, than the number printed here.
``unique_propositions_text_only`` is reported beside it as a diagnostic only:
the same grouping with the scope part dropped, so a reader can see how much of
the split is the scope key and how much is the text itself. The headline count
is always ``unique_propositions``.

Disposition of an observation is the claim-level ledger disposition:
``epistemic[claim_id]`` when the sealed record carries it, otherwise the last
``ledger_revisions`` entry for that claim, otherwise a fallback derived from
the claim's evidence packets that mirrors the ledger rule (adopt and reject
together resolve to ``unknown``). A proposition is ``contested`` when its
observations carry opposed decisive dispositions: at least one ``adopt`` and
at least one ``reject``.

    python scripts/recount_propositions.py <run-dir> [<run-dir> ...]
    python scripts/recount_propositions.py <run-dir> --format markdown
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_swarm.proposition_identity import (  # noqa: E402
    NORMALIZATION_ID,
    normalize_claim_text,
    observation_disposition,
    proposition_key,
    summarize_propositions,
)

RECORD_CANDIDATES = (
    "final/research-record.v1.json",
    "final/controller-result.v1.json",
)


def recount_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Group the sealed claim rows of one run into propositions."""

    return summarize_propositions(record)


def load_sealed_record(run_dir: Path) -> tuple[Mapping[str, Any], str]:
    """Read the sealed record of a run. Never writes to the archive."""

    for relative in RECORD_CANDIDATES:
        path = run_dir / relative
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8")), relative
    raise FileNotFoundError(
        f"no sealed record under {run_dir}: expected one of {', '.join(RECORD_CANDIDATES)}"
    )


def _roster_shape(run_dir: Path) -> tuple[int | None, str | None]:
    path = run_dir / "roster.v1.json"
    if not path.is_file():
        return None, None
    roster = json.loads(path.read_text(encoding="utf-8"))
    members = roster.get("members")
    width = len(members) if isinstance(members, list) else None
    topology = roster.get("topology")
    return width, topology if isinstance(topology, str) else None


def recount_run(run_dir: Path | str) -> dict[str, Any]:
    """Recount one sealed run directory and describe the cell it belongs to."""

    run_dir = Path(run_dir)
    record, relative = load_sealed_record(run_dir)
    width, topology = _roster_shape(run_dir)
    report = {
        "run_id": str(record.get("run_id") or run_dir.name),
        "run_dir": str(run_dir),
        "record_source": relative,
        "state": record.get("state"),
        "width": width,
        "topology": topology,
    }
    report.update(recount_record(record))
    return report


def render_markdown(
    rows: Sequence[Mapping[str, Any]], *, widths: Iterable[int] = ()
) -> str:
    """One markdown row per run, plus a placeholder for each missing width."""

    header = (
        "| width | run_id | state | observations | unique_propositions "
        "| contested | obs/prop |"
    )
    lines = [header, "| --- | --- | --- | --- | --- | --- | --- |"]
    measured = {row.get("width") for row in rows}
    ordered = sorted(rows, key=lambda row: (row.get("width") or 0, str(row.get("run_id"))))
    for row in ordered:
        lines.append(
            "| {width} | `{run_id}` | {state} | {observations} | {unique} | {contested} "
            "| {ratio} |".format(
                width=row.get("width") if row.get("width") is not None else "?",
                run_id=row.get("run_id"),
                state=row.get("state"),
                observations=row.get("observations"),
                unique=row.get("unique_propositions"),
                contested=row.get("contested_propositions"),
                ratio=row.get("observations_per_proposition"),
            )
        )
    for width in sorted(set(widths) - measured):
        lines.append(f"| {width} | no sealed run available | — | — | — | — | — |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path, help="sealed run directories")
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="stdout shape (default: json)",
    )
    parser.add_argument(
        "--width",
        type=int,
        action="append",
        default=[],
        help="width expected in the table; unmeasured widths are marked",
    )
    args = parser.parse_args(argv)
    rows = [recount_run(run_dir) for run_dir in args.runs]
    if args.format == "markdown":
        print(render_markdown(rows, widths=args.width))
    else:
        print(
            json.dumps(
                {"normalization": NORMALIZATION_ID, "runs": rows},
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
