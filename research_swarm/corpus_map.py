"""Structural map of local material for BATCHES lot planning.

Reads names, sizes, and mtimes. Never opens file bodies. A unit is a causal
group (session plus the subagents and turn-parts the name encodes). Units
larger than the worker ceiling are listed, not split.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .local_sources import MAX_LOCAL_SOURCE_TOTAL_BYTES


SCHEMA_VERSION = "corpus-map.v1"

_UUID = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?:--p\d+)?(\.[A-Za-z0-9]+)$",
    re.IGNORECASE,
)
_CHILD = re.compile(
    r"^([0-9a-f]{8})__(?:subagents|wf)_.+$",
    re.IGNORECASE,
)
_PART = re.compile(r"--p\d+(?=\.[^.]+$)", re.IGNORECASE)


def map_corpus(
    root: Path,
    *,
    ceiling_bytes: int | None = None,
) -> dict[str, Any]:
    """Return a unit graph and a proposed partition. The proposal is editable."""

    base = root.expanduser().resolve()
    if not base.is_dir():
        raise FileNotFoundError(str(base))
    ceiling = (
        MAX_LOCAL_SOURCE_TOTAL_BYTES if ceiling_bytes is None else int(ceiling_bytes)
    )
    if ceiling <= 0:
        raise ValueError("ceiling_bytes must be > 0")
    files = tuple(_iter_files(base))
    units = _group_units(files)
    for unit in units:
        weight = int(unit["weight_bytes"])
        unit["fits_ceiling"] = weight <= ceiling
        unit["excess_bytes"] = 0 if weight <= ceiling else weight - ceiling
    over = [unit for unit in units if not unit["fits_ceiling"]]
    proposed = _propose_lots(
        [unit for unit in units if unit["fits_ceiling"]],
        ceiling=ceiling,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "root": str(base),
        "ceiling_bytes": ceiling,
        "files": len(files),
        "bytes": sum(item["bytes"] for item in files),
        "units": units,
        "over_ceiling": over,
        "proposed_lots": proposed,
    }


def _iter_files(base: Path) -> Iterable[dict[str, Any]]:
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        stat = path.stat()
        relative = path.relative_to(base).as_posix()
        yield {
            "path": relative,
            "name": path.name,
            "bytes": int(stat.st_size),
            "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z"),
        }


def _group_units(files: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    sessions: dict[str, list[dict[str, Any]]] = {}
    children: dict[str, list[dict[str, Any]]] = {}
    leftovers: list[dict[str, Any]] = []
    uuid_by_prefix: dict[str, str] = {}
    for item in files:
        match = _UUID.match(item["name"])
        if match:
            uuid = match.group(1).lower()
            sessions.setdefault(uuid, []).append(item)
            uuid_by_prefix.setdefault(uuid[:8], uuid)
            continue
        stripped = _PART.sub("", item["name"])
        child = _CHILD.match(stripped)
        if child:
            children.setdefault(child.group(1).lower(), []).append(item)
            continue
        leftovers.append(item)
    units: list[dict[str, Any]] = []
    used_prefixes: set[str] = set()
    for uuid, members in sessions.items():
        prefix = uuid[:8]
        members = list(members) + children.get(prefix, [])
        used_prefixes.add(prefix)
        units.append(
            _unit(
                unit_id=f"claude:{uuid}",
                kind="claude_session",
                files=members,
            )
        )
    for prefix, members in children.items():
        if prefix in used_prefixes:
            continue
        units.append(
            _unit(
                unit_id=f"claude-prefix:{prefix}",
                kind="claude_orphan_prefix",
                files=members,
            )
        )
    for item in leftovers:
        units.append(
            _unit(
                unit_id=f"file:{item['path']}",
                kind="file",
                files=[item],
            )
        )
    units.sort(key=lambda row: row["unit_id"])
    return units


def _unit(*, unit_id: str, kind: str, files: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(files, key=lambda item: item["path"])
    return {
        "unit_id": unit_id,
        "kind": kind,
        "weight_bytes": sum(item["bytes"] for item in ordered),
        "files": [
            {
                "path": item["path"],
                "bytes": item["bytes"],
                "mtime": item["mtime"],
            }
            for item in ordered
        ],
    }


def _propose_lots(
    units: list[dict[str, Any]],
    *,
    ceiling: int,
) -> list[dict[str, Any]]:
    """First-fit decreasing. A proposal the launcher can edit, not a seal."""

    ordered = sorted(units, key=lambda item: (-int(item["weight_bytes"]), item["unit_id"]))
    lots: list[dict[str, Any]] = []
    for unit in ordered:
        weight = int(unit["weight_bytes"])
        placed = False
        for lot in lots:
            if lot["weight_bytes"] + weight <= ceiling:
                lot["unit_ids"].append(unit["unit_id"])
                lot["weight_bytes"] += weight
                placed = True
                break
        if not placed:
            lots.append(
                {
                    "lot_id": f"lot-{len(lots) + 1:03d}",
                    "unit_ids": [unit["unit_id"]],
                    "weight_bytes": weight,
                    "fits_ceiling": True,
                }
            )
    return lots
