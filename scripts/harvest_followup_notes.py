#!/usr/bin/env python3
"""Harvest the "Notes for a later run" sections parked at the end of run reports.

Every CLIENT_SELECTED run that finished with open follow-ups printed them under
that heading instead of blocking the report (ADR-0034/ADR-0040). Those notes are
proposals the swarm's own workers wrote and nobody read back. This walks the live
work roots, pulls the notes out of each retained report, and emits them as a
deduplicated lead list.

Read-only: opens every catalog.sqlite in immutable mode and writes one JSON file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

NOTES_HEADING = re.compile(
    r"^#{1,6}\s*Notes?\s+for\s+a\s+later\s+run\s*$", re.IGNORECASE | re.MULTILINE
)
NEXT_HEADING = re.compile(r"^#{1,6}\s+\S", re.MULTILINE)
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?P<text>.+?)\s*$")
REPORT_ARTIFACT = re.compile(r"report", re.IGNORECASE)


def default_work_root_base() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "research-swarm"
    return Path.home() / ".local" / "share" / "research-swarm"


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _resolve_artifact(work_root: Path, run_id: str, relative_path: str) -> Path | None:
    """The catalog stores paths, not bytes; try the known archive layouts."""

    rel = Path(str(relative_path))
    candidates = [
        work_root / "runs" / run_id / rel,
        work_root / run_id / rel,
        work_root / rel,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def iter_reports(catalog: Path) -> Iterator[tuple[str, str, str]]:
    """Yield (run_id, artifact_id, text) for every retained report-like artifact."""

    work_root = catalog.parent
    uri = f"file:{catalog.as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    try:
        if "artifacts" not in _tables(conn):
            return
        cols = _columns(conn, "artifacts")
        if not {"run_id", "artifact_id", "relative_path"} <= set(cols):
            return
        rows = conn.execute(
            "SELECT run_id, artifact_id, relative_path FROM artifacts"
        ).fetchall()
    finally:
        conn.close()
    for run_id, artifact_id, relative_path in rows:
        # Only the report carries the parked notes. Retained source bytes are
        # multi-megabyte and scanning them turns this into a disk crawl.
        if not REPORT_ARTIFACT.search(str(artifact_id)):
            continue
        path = _resolve_artifact(work_root, str(run_id), str(relative_path))
        if path is None:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "notes for a later run" in text.lower():
            yield str(run_id), str(artifact_id), text


def extract_notes(text: str) -> list[str]:
    """Return the bullet lines under every 'Notes for a later run' heading."""

    notes: list[str] = []
    for match in NOTES_HEADING.finditer(text):
        start = match.end()
        following = NEXT_HEADING.search(text, start)
        block = text[start : following.start() if following else len(text)]
        for line in block.splitlines():
            bullet = BULLET.match(line)
            if not bullet:
                continue
            note = bullet.group("text").strip()
            if note:
                notes.append(note)
    return notes


def normalise(note: str) -> str:
    collapsed = re.sub(r"\s+", " ", note).strip().lower()
    collapsed = re.sub(r"[^a-z0-9 ]+", "", collapsed)
    return collapsed


def harvest(base: Path) -> dict[str, Any]:
    roots = sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    leads: dict[str, dict[str, Any]] = {}
    per_run: list[dict[str, Any]] = []
    for root in roots:
        catalog = root / "catalog.sqlite"
        if not catalog.is_file():
            continue
        for run_id, artifact_id, text in iter_reports(catalog):
            notes = extract_notes(text)
            if not notes:
                continue
            per_run.append(
                {
                    "work_root": root.name,
                    "run_id": run_id,
                    "artifact_id": artifact_id,
                    "note_count": len(notes),
                }
            )
            for note in notes:
                key = normalise(note)
                if not key:
                    continue
                entry = leads.setdefault(
                    key,
                    {
                        "lead_id": "lead-" + hashlib.sha256(key.encode()).hexdigest()[:12],
                        "note": note,
                        "occurrences": 0,
                        "run_ids": [],
                    },
                )
                entry["occurrences"] += 1
                if run_id not in entry["run_ids"]:
                    entry["run_ids"].append(run_id)
    ordered = sorted(
        leads.values(), key=lambda row: (-row["occurrences"], row["lead_id"])
    )
    return {
        "schema_version": "followup-note-harvest.v1",
        "work_root_base": str(base),
        "work_roots_scanned": len(roots),
        "runs_with_notes": len(per_run),
        "raw_note_count": sum(row["note_count"] for row in per_run),
        "distinct_lead_count": len(ordered),
        "per_run": per_run,
        "leads": ordered,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    base = (args.base or default_work_root_base()).expanduser().resolve()
    report = harvest(base)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "work_roots_scanned": report["work_roots_scanned"],
                "runs_with_notes": report["runs_with_notes"],
                "raw_note_count": report["raw_note_count"],
                "distinct_lead_count": report["distinct_lead_count"],
                "out": str(args.out),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
