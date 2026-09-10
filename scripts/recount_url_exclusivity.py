#!/usr/bin/env python3
"""Recount per-URL exclusivity from pre-deduplication retrieval events.

``scripts/replay_sealed_run.py`` calls a URL exclusive when its surviving
canonical node carries exactly one ``branch_id``. Merge aliases the second
member's node onto the first, so a URL that two lenses fetched independently
still reads as exclusive to one of them. This script rebuilds ``discovered_by``
per URL from the ``source_retrieved`` journal of a sealed run, which is written
per attempt before merge collapses duplicates, and reports how much of the
sealed source set the journal can attribute at all.

Read-only: it opens the sealed run tree and nothing else. No provider call, no
write to the run directory, no write to the catalog.

URL normalization is the one ``replay_sealed_run`` measures with (lowercase
scheme and host, trailing slash trimmed, query kept, fragment dropped), so the
two exclusivity numbers are directly comparable.

    python scripts/recount_url_exclusivity.py --run <path-to-sealed-run-dir>
    python scripts/recount_url_exclusivity.py --runs-dir <dir> --run-id <rs_id>
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROSTER_FILE = "roster.v1.json"
RESULT_FILE = Path("final") / "controller-result.v1.json"
JOURNAL_FILE = Path("runtime") / "events.v1.jsonl"
RETRIEVAL_EVENT = "source_retrieved"
ARTIFACT_URL_FIELDS = ("url", "final_url", "original_url")


class RecountError(Exception):
    """A sealed run cannot be recounted: missing, unreadable or malformed."""


def canonical_measurement_url(url: str) -> str:
    """Normalize ``url`` the way the sealed width table already measures it."""

    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _is_http(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RecountError(f"missing file: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RecountError(f"unreadable file: {path}: {error}") from error
    if not isinstance(payload, dict):
        raise RecountError(f"not a JSON object: {path}")
    return payload


def _iter_retrieval_events(path: Path) -> Iterable[Mapping[str, Any]]:
    if not path.is_file():
        raise RecountError(f"missing file: {path}")
    try:
        with path.open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                text = line.strip()
                if not text:
                    continue
                try:
                    event = json.loads(text)
                except json.JSONDecodeError as error:
                    raise RecountError(f"malformed event at {path}:{number}: {error}") from error
                if not isinstance(event, dict):
                    raise RecountError(f"event is not an object at {path}:{number}")
                if event.get("event_type") != RETRIEVAL_EVENT:
                    continue
                payload = event.get("payload")
                if not isinstance(payload, Mapping):
                    raise RecountError(f"event payload is not an object at {path}:{number}")
                yield payload
    except OSError as error:
        raise RecountError(f"unreadable file: {path}: {error}") from error


def _member_by_branch(result: Mapping[str, Any]) -> dict[str, str]:
    bindings = result.get("roster_bindings")
    if not isinstance(bindings, Mapping):
        return {}
    members: dict[str, str] = {}
    for branch_id, member in bindings.items():
        if isinstance(member, Mapping) and member.get("member_id"):
            members[str(branch_id)] = str(member["member_id"])
    return members


def _member_by_attempt(
    result: Mapping[str, Any], member_by_branch: Mapping[str, str]
) -> dict[str, str]:
    members: dict[str, str] = {}
    for row in result.get("attempts") or []:
        if not isinstance(row, Mapping):
            continue
        attempt_id = row.get("attempt_id")
        member = member_by_branch.get(str(row.get("branch_id")))
        if attempt_id and member:
            members[str(attempt_id)] = member
    return members


def _sealed_url_by_source_id(result: Mapping[str, Any]) -> dict[str, str]:
    urls: dict[str, str] = {}
    for source in result.get("sources") or []:
        if not isinstance(source, Mapping) or not source.get("source_id"):
            continue
        url = None
        if _is_http(source.get("url")):
            url = str(source["url"])
        else:
            url = next(
                (str(item) for item in source.get("observed_urls") or [] if _is_http(item)),
                None,
            )
        if url:
            urls[str(source["source_id"])] = canonical_measurement_url(url)
    return urls


def _resolve_alias(source_id: str, aliases: Mapping[str, Any]) -> str:
    seen: set[str] = set()
    current = source_id
    while current in aliases and current not in seen:
        seen.add(current)
        current = str(aliases[current])
    return current


def _event_url(
    payload: Mapping[str, Any],
    sealed_urls: Mapping[str, str],
    aliases: Mapping[str, Any],
) -> str | None:
    if _is_http(payload.get("url")):
        return canonical_measurement_url(str(payload["url"]))
    artifact = payload.get("artifact")
    if isinstance(artifact, Mapping):
        for field in ARTIFACT_URL_FIELDS:
            if _is_http(artifact.get(field)):
                return canonical_measurement_url(str(artifact[field]))
    for field in ("source_id", "provider_source_id"):
        raw = payload.get(field)
        if not raw:
            continue
        resolved = sealed_urls.get(_resolve_alias(str(raw), aliases)) or sealed_urls.get(str(raw))
        if resolved:
            return resolved
    return None


def _event_member(
    payload: Mapping[str, Any],
    member_by_attempt: Mapping[str, str],
    member_by_branch: Mapping[str, str],
    member_by_source_prefix: Mapping[str, str],
) -> str | None:
    member = member_by_attempt.get(str(payload.get("attempt_id")))
    if member:
        return member
    member = member_by_branch.get(str(payload.get("branch_id")))
    if member:
        return member
    for field in ("provider_source_id", "source_id"):
        raw = payload.get(field)
        if not raw:
            continue
        text = str(raw)
        for prefix, candidate in member_by_source_prefix.items():
            if text.startswith(prefix):
                return candidate
    return None


def _post_dedup_exclusive(
    result: Mapping[str, Any],
    member_by_branch: Mapping[str, str],
    sealed_urls: Mapping[str, str],
) -> set[str]:
    """The current rule, generalized to any ``member_id`` shape."""

    url_members: dict[str, set[str]] = defaultdict(set)
    for source in result.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        url = sealed_urls.get(str(source.get("source_id")))
        member = member_by_branch.get(str(source.get("branch_id")))
        if url and member:
            url_members[url].add(member)
    return {url for url, members in url_members.items() if len(members) == 1}


def recount_run(run_dir: Path) -> dict[str, Any]:
    """Rebuild ``discovered_by`` per URL for one sealed run directory."""

    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise RecountError(f"missing run directory: {run_dir}")
    roster = _read_json(run_dir / ROSTER_FILE)
    result = _read_json(run_dir / RESULT_FILE)

    member_by_branch = _member_by_branch(result)
    member_by_attempt = _member_by_attempt(result, member_by_branch)
    member_by_source_prefix = {
        f"source:{attempt_id}:": member for attempt_id, member in member_by_attempt.items()
    }
    sealed_urls = _sealed_url_by_source_id(result)
    aliases = result.get("source_aliases")
    aliases = aliases if isinstance(aliases, Mapping) else {}

    url_members: dict[str, set[str]] = defaultdict(set)
    unattributed_urls: set[str] = set()
    events_total = 0
    events_without_url = 0
    events_without_member = 0
    for payload in _iter_retrieval_events(run_dir / JOURNAL_FILE):
        events_total += 1
        url = _event_url(payload, sealed_urls, aliases)
        member = _event_member(
            payload, member_by_attempt, member_by_branch, member_by_source_prefix
        )
        if member is None:
            events_without_member += 1
        if url is None:
            events_without_url += 1
            continue
        if member is None:
            unattributed_urls.add(url)
            continue
        url_members[url].add(member)

    attributed = set(url_members)
    sealed_unique = set(sealed_urls.values())
    seen_urls = attributed | unattributed_urls
    shared = sorted(url for url, members in url_members.items() if len(members) >= 2)
    post_dedup_exclusive = _post_dedup_exclusive(result, member_by_branch, sealed_urls)
    return {
        "run_id": str(result.get("run_id") or run_dir.name),
        "run_dir": str(run_dir),
        "roster_width": len(roster.get("members") or []),
        "topology": roster.get("topology"),
        "selection_mode": roster.get("selection_mode"),
        "urls_with_attribution": len(attributed),
        "n_web_exclusive": sum(1 for members in url_members.values() if len(members) == 1),
        "shared_urls": len(shared),
        "urls_without_attribution": len(unattributed_urls - attributed),
        "post_dedup_n_web_exclusive": len(post_dedup_exclusive),
        "post_dedup_exclusive_but_shared": len(post_dedup_exclusive & set(shared)),
        "sealed_unique_urls": len(sealed_unique),
        "sealed_urls_without_retrieval_event": len(sealed_unique - seen_urls),
        "attributed_urls_outside_sealed_sources": len(attributed - sealed_unique),
        "attribution_coverage": (
            len(attributed & sealed_unique) / len(sealed_unique) if sealed_unique else 0.0
        ),
        "max_discovering_members": max((len(m) for m in url_members.values()), default=0),
        "events": {
            "source_retrieved": events_total,
            "without_url": events_without_url,
            "without_member": events_without_member,
        },
        "shared_url_detail": [
            {"url": url, "discovered_by": sorted(url_members[url])} for url in shared
        ],
        "unattributed_urls": sorted(unattributed_urls - attributed),
    }


def select_run_dirs(
    runs: Sequence[str], runs_dir: str | None, run_ids: Sequence[str]
) -> list[Path]:
    selected = [Path(item) for item in runs]
    if runs_dir is not None:
        root = Path(runs_dir)
        if not root.is_dir():
            raise RecountError(f"missing runs directory: {root}")
        if run_ids:
            selected.extend(root / run_id for run_id in run_ids)
        else:
            selected.extend(
                sorted(child for child in root.iterdir() if (child / ROSTER_FILE).is_file())
            )
    elif run_ids:
        raise RecountError("--run-id requires --runs-dir")
    if not selected:
        raise RecountError("no run selected: pass --run or --runs-dir")
    return selected


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--run", action="append", default=[], help="path to a sealed run directory"
    )
    parser.add_argument("--runs-dir", default=None, help="directory holding sealed runs")
    parser.add_argument(
        "--run-id", action="append", default=[], help="run id inside --runs-dir"
    )
    parser.add_argument("--out", default=None, help="write the JSON report here")
    args = parser.parse_args(argv)

    try:
        run_dirs = select_run_dirs(args.run, args.runs_dir, args.run_id)
        reports = [recount_run(run_dir) for run_dir in run_dirs]
    except RecountError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    payload = json.dumps({"runs": reports}, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
