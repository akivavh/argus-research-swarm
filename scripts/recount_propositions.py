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
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

NORMALIZATION_ID = "exact-text-scope.v1"
ABSENT = "<absent>"
DECISIVE_ADOPT = "adopt"
DECISIVE_REJECT = "reject"
RECORD_CANDIDATES = (
    "final/research-record.v1.json",
    "final/controller-result.v1.json",
)
_WHITESPACE = re.compile(r"\s+", re.UNICODE)


def normalize_claim_text(text: Any) -> str:
    """Case-folded NFKC text with whitespace runs collapsed. Nothing else."""

    if not isinstance(text, str):
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _WHITESPACE.sub(" ", folded).strip()


def _scope_token(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ABSENT
    return unicodedata.normalize("NFKC", value).casefold().strip()


def scope_key(
    claim: Mapping[str, Any], evidence_rows: Sequence[Mapping[str, Any]]
) -> tuple[str, str, tuple[str, ...]]:
    """Claim type, temporal scope and the evidence scopes bound to the claim."""

    evidence_scopes = sorted({_scope_token(row.get("scope")) for row in evidence_rows})
    return (
        _scope_token(claim.get("claim_type")),
        _scope_token(claim.get("temporal_scope")),
        tuple(evidence_scopes),
    )


def proposition_key(
    claim: Mapping[str, Any], evidence_rows: Sequence[Mapping[str, Any]]
) -> tuple[str, tuple[str, str, tuple[str, ...]], str]:
    """Conservative proposition identity: exact normalised text plus scope."""

    text = normalize_claim_text(claim.get("text"))
    unmergeable = "" if text else str(claim.get("claim_id") or id(claim))
    return (text, scope_key(claim, evidence_rows), unmergeable)


def observation_disposition(
    claim_id: str,
    *,
    epistemic: Mapping[str, Any],
    ledger_revisions: Sequence[Mapping[str, Any]],
    evidence_rows: Sequence[Mapping[str, Any]],
) -> str:
    """Claim-level disposition: epistemic, then ledger, then packets."""

    recorded = epistemic.get(claim_id)
    if isinstance(recorded, str) and recorded.strip():
        return recorded.strip()
    for row in reversed(list(ledger_revisions)):
        if row.get("claim_id") != claim_id:
            continue
        value = row.get("disposition")
        if isinstance(value, str) and value.strip():
            return value.strip()
        break
    decisive = {
        str(row.get("disposition") or "").strip()
        for row in evidence_rows
        if str(row.get("disposition") or "").strip()
    }
    if DECISIVE_ADOPT in decisive and DECISIVE_REJECT in decisive:
        return "unknown"
    for candidate in (DECISIVE_REJECT, DECISIVE_ADOPT, "followup_required"):
        if candidate in decisive:
            return candidate
    return "unknown"


def _evidence_by_claim(record: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in record.get("evidence") or []:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "")
        if claim_id:
            grouped[claim_id].append(row)
    return grouped


def recount_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Group the sealed claim rows of one run into propositions."""

    epistemic = record.get("epistemic")
    epistemic = epistemic if isinstance(epistemic, Mapping) else {}
    ledger = [
        row for row in (record.get("ledger_revisions") or []) if isinstance(row, Mapping)
    ]
    by_claim = _evidence_by_claim(record)

    groups: dict[Any, dict[str, Any]] = {}
    text_only: set[Any] = set()
    dispositions: Counter[str] = Counter()
    observations = 0
    for claim in record.get("claims") or []:
        if not isinstance(claim, Mapping):
            continue
        observations += 1
        claim_id = str(claim.get("claim_id") or "")
        packets = by_claim.get(claim_id, [])
        key = proposition_key(claim, packets)
        disposition = observation_disposition(
            claim_id,
            epistemic=epistemic,
            ledger_revisions=ledger,
            evidence_rows=packets,
        )
        dispositions[disposition] += 1
        group = groups.setdefault(
            key, {"observations": 0, "dispositions": set(), "lenses": set()}
        )
        group["observations"] += 1
        group["dispositions"].add(disposition)
        group["lenses"].add(str(claim.get("owner_branch_id") or ""))
        text_only.add((key[0], key[2]))

    unique = len(groups)
    contested = sum(
        1
        for group in groups.values()
        if DECISIVE_ADOPT in group["dispositions"]
        and DECISIVE_REJECT in group["dispositions"]
    )
    duplicated = sum(1 for group in groups.values() if group["observations"] > 1)
    multi_lens = sum(1 for group in groups.values() if len(group["lenses"]) > 1)
    largest = max((group["observations"] for group in groups.values()), default=0)
    return {
        "normalization": NORMALIZATION_ID,
        "observations": observations,
        "unique_propositions": unique,
        "unique_propositions_text_only": len(text_only),
        "contested_propositions": contested,
        "duplicated_propositions": duplicated,
        "propositions_with_multiple_lenses": multi_lens,
        "max_observations_on_one_proposition": largest,
        "observations_per_proposition": round(observations / unique, 3) if unique else 0.0,
        "dispositions": dict(sorted(dispositions.items())),
    }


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
