#!/usr/bin/env python3
"""Deterministic citation-literalness gate for source packets.

A packet may only claim `primary_confirmation_status == "verified"` when the
recorded confirmation quote is actually present in the cited document. This
module downloads each cited source and checks literal presence. It calls no
model, judges no semantics, and never rewrites the input run.

Observed failure it targets: packets whose confirmation quote paraphrases the
originating social post ("repo link and description directly from post") while
citing a documentation URL the swarm never opened.

Exit codes: 0 gate passed, 1 gate failed, 2 usage/IO error.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse
from urllib.request import Request, urlopen

SCHEMA_VERSION = "citation-literalness-report.v1"
USER_AGENT = "Mozilla/5.0 (compatible; citation-literalness/1.0)"
SOCIAL_HOSTS = {"x.com", "twitter.com", "www.x.com", "mobile.x.com"}
MIN_FRAGMENT_CHARS = 30
RELAXED_WINDOW_WORDS = 12
MIN_BODY_CHARS = 200
FETCH_ATTEMPTS = 4
FETCH_BACKOFF_SECONDS = 1.5

VERDICT_LITERAL = "LITERAL"
VERDICT_PARTIAL = "LITERAL_PARTIAL"
VERDICT_ABSENT = "NOT_IN_SOURCE"
VERDICT_UNREACHABLE = "UNREACHABLE"
VERDICT_NO_QUOTE = "NO_TESTABLE_QUOTE"
VERDICT_NO_URL = "NO_CONFIRMATION_URL"
VERDICT_SOCIAL = "SOCIAL_URL_NOT_FETCHABLE"

FAILING_VERDICTS = {VERDICT_ABSENT}


def normalize(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"[‘’“”]", "'", text)
    return re.sub(r"\s+", " ", text).lower().strip()


def strip_markup(raw: bytes) -> str:
    text = raw.decode("utf-8", "ignore")
    text = re.sub(r"(?is)<(script|style|svg)[^>]*>.*?</\1>", " ", text)
    return re.sub(r"(?s)<[^>]+>", " ", text)


def source_candidates(url: str) -> Iterator[tuple[str, bool]]:
    """Yield (url, is_raw_text). GitHub repo roots resolve to their README."""
    parsed = urlparse(url)
    if parsed.netloc in {"github.com", "www.github.com"}:
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2:
            owner, repo = parts[0], parts[1]
            for name in ("README.md", "readme.md", "README.rst", "README"):
                yield f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/{name}", True
    yield url, False


def cache_path(cache_dir: Path, url: str) -> Path:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    return cache_dir / f"{digest}.txt"


def fetch_body(
    url: str,
    cache_dir: Path | None,
    timeout: int,
    *,
    attempts: int = FETCH_ATTEMPTS,
) -> str | None:
    """Download a cited source, retrying transient refusals.

    Two behaviours here decide whether this auditor measures the corpus or its
    own network luck. It retries with backoff, because a host that rate-limits
    a burst answers fine a moment later: auditing A0's 38 verified packets on
    2026-08-19 sent twelve Crossref citations to UNREACHABLE while the same
    URLs returned 200 by hand. And it never caches a failure, because writing
    an empty body on refusal turns one transient 429 into a permanent
    "unverifiable" verdict for every future run.
    """

    if cache_dir is not None:
        cached = cache_path(cache_dir, url)
        if cached.exists():
            body = cached.read_text(encoding="utf-8")
            if body:
                return body
    for candidate, is_raw in source_candidates(url):
        for attempt in range(attempts):
            try:
                with urlopen(
                    Request(candidate, headers={"User-Agent": USER_AGENT}),
                    timeout=timeout,
                ) as response:
                    raw = response.read()
            except Exception:
                if attempt + 1 < attempts:
                    time.sleep(FETCH_BACKOFF_SECONDS * (2**attempt))
                continue
            text = raw.decode("utf-8", "ignore") if is_raw else strip_markup(raw)
            if len(text.strip()) < MIN_BODY_CHARS:
                break
            body = normalize(text)
            if cache_dir is not None:
                cache_path(cache_dir, url).write_text(body, encoding="utf-8")
            return body
    return None


def testable_fragments(quote: str) -> list[str]:
    """Split a quote on ellipses/newlines and keep substantial chunks."""
    fragments = []
    for part in re.split(r"\.{2,}|…|\n", quote):
        cleaned = normalize(part).strip(" .,;:'\"")
        if len(cleaned) >= MIN_FRAGMENT_CHARS:
            fragments.append(cleaned)
    if not fragments:
        whole = normalize(quote)
        if len(whole) >= 20:
            fragments.append(whole)
    return fragments


def evaluate(packet: dict[str, Any], cache_dir: Path | None, timeout: int) -> dict[str, Any]:
    url = packet["url"]
    result = {
        "source_id": packet["source_id"],
        "url": url,
        "quote": packet["quote"],
        "claim": packet["claim"],
        "verdict": VERDICT_ABSENT,
        "matched_fragment": None,
    }
    if urlparse(url).netloc in SOCIAL_HOSTS:
        result["verdict"] = VERDICT_SOCIAL
        return result
    body = fetch_body(url, cache_dir, timeout)
    if body is None:
        result["verdict"] = VERDICT_UNREACHABLE
        return result
    fragments = testable_fragments(packet["quote"])
    if not fragments:
        result["verdict"] = VERDICT_NO_QUOTE
        return result
    for fragment in fragments:
        if fragment in body:
            result["verdict"] = VERDICT_LITERAL
            result["matched_fragment"] = fragment[:120]
            return result
        words = fragment.split()
        if len(words) >= RELAXED_WINDOW_WORDS:
            window = " ".join(words[:RELAXED_WINDOW_WORDS])
            if window in body:
                result["verdict"] = VERDICT_PARTIAL
                result["matched_fragment"] = window[:120]
                return result
    return result


def load_packets(path: Path, status: str) -> list[dict[str, Any]]:
    packets = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if status != "*" and row.get("primary_confirmation_status") != status:
                continue
            quote = (
                row.get("primary_confirmation_quote")
                if "primary_confirmation_quote" in row
                else row.get("primary_confirmation_quote_or_observation")
            )
            packets.append(
                {
                    "source_id": row.get("source_id"),
                    "url": (row.get("primary_confirmation_url") or "").strip(),
                    "quote": (quote or "").strip(),
                    "claim": (row.get("claim") or "")[:200],
                }
            )
    return packets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packets", type=Path, required=True, help="source_packets.jsonl to audit")
    parser.add_argument("--status", default="verified", help="confirmation status to audit ('*' for all)")
    parser.add_argument("--report", type=Path, help="write the full JSON report here")
    parser.add_argument("--cache-dir", type=Path, help="cache downloaded sources here for free re-runs")
    parser.add_argument("--max-absent-ratio", type=float, default=0.10,
                        help="gate threshold over testable packets; exceed it and the gate fails")
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()

    if not args.packets.is_file():
        print(f"packets file not found: {args.packets}", file=sys.stderr)
        return 2
    if args.cache_dir is not None:
        args.cache_dir.mkdir(parents=True, exist_ok=True)

    packets = load_packets(args.packets, args.status)
    testable = [p for p in packets if p["url"] and p["quote"]]
    untestable = len(packets) - len(testable)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda p: evaluate(p, args.cache_dir, args.timeout), testable))

    counts = Counter(r["verdict"] for r in results)
    absent = counts[VERDICT_ABSENT]
    checked = sum(counts[v] for v in (VERDICT_LITERAL, VERDICT_PARTIAL, VERDICT_ABSENT))
    ratio = absent / checked if checked else 0.0
    passed = ratio <= args.max_absent_ratio

    print(f"packets con status '{args.status}': {len(packets)}")
    print(f"  sin url o sin cita (no comprobables): {untestable}")
    for verdict, count in counts.most_common():
        share = f"{count * 100.0 / len(results):5.1f}%" if results else "  n/a"
        print(f"  {verdict:26s} {count:5d}  {share}")
    print(f"\ncitas ausentes / comprobadas: {absent}/{checked} = {ratio:.1%} "
          f"(umbral {args.max_absent_ratio:.0%}) -> {'PASS' if passed else 'FAIL'}")

    if args.report:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "packets_path": str(args.packets),
            "status_filter": args.status,
            "packet_count": len(packets),
            "untestable_count": untestable,
            "verdict_counts": dict(counts),
            "absent_ratio_over_checked": ratio,
            "max_absent_ratio": args.max_absent_ratio,
            "gate_passed": passed,
            "results": results,
        }
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"reporte -> {args.report}")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
