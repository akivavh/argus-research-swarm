"""Host class of a retained source: x, web, or local.

Derived from locators the run already stored. x.com, twitter.com, and t.co
(including a resolved t.co final URL) are `x`. Owner-provided local files are
`local`. Everything else with an HTTP(S) locator is `web`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit


X_HOSTS = frozenset({"x.com", "twitter.com", "t.co"})
ORIGIN_CLASSES = ("x", "web", "local")
NATIVE_TOOL_CALL_ORDER = ("XSearch", "WebSearch", "WebFetch")
DISCOVERY_KINDS = frozenset({"lead", "signal", "echo"})
VERIFICATION_CLASSES = ("only_x", "x_verified_web", "only_web")
ORIGIN_CONTRIBUTION_KEYS = (
    "retained",
    "exclusive",
    "leads",
    "verified_via",
    "supporting_claims",
)


def _hostname(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        host = (urlsplit(url.strip()).hostname or "").casefold()
    except ValueError:
        return None
    return host or None


def _host_is_x(host: str | None) -> bool:
    if not host:
        return False
    return any(host == candidate or host.endswith(f".{candidate}") for candidate in X_HOSTS)


def _locators(
    url: str | None,
    *,
    final_url: str | None = None,
    observed_urls: Sequence[Any] = (),
) -> list[str]:
    locators: list[str] = []
    for item in (url, final_url, *observed_urls):
        if isinstance(item, str) and item.strip() and item.strip() not in locators:
            locators.append(item.strip())
    return locators


def source_origin(
    url: str | None,
    *,
    final_url: str | None = None,
    declaration_kind: str | None = None,
    observed_urls: Sequence[Any] = (),
) -> str:
    if declaration_kind == "local_source":
        return "local"
    locators = _locators(url, final_url=final_url, observed_urls=observed_urls)
    if not locators:
        return "local"
    if any(_host_is_x(_hostname(item)) for item in locators):
        return "x"
    return "web"


def origin_for_source(source: Mapping[str, Any]) -> str:
    observed = source.get("observed_urls") or ()
    if not isinstance(observed, (list, tuple)):
        observed = ()
    return source_origin(
        source.get("url") if isinstance(source.get("url"), str) else None,
        final_url=source.get("final_url")
        if isinstance(source.get("final_url"), str)
        else None,
        declaration_kind=source.get("declaration_kind")
        if isinstance(source.get("declaration_kind"), str)
        else None,
        observed_urls=observed,
    )


def origin_for_coverage_row(row: Mapping[str, Any]) -> str:
    url = row.get("url") if isinstance(row.get("url"), str) else None
    if url:
        return source_origin(url)
    return "local"


def _locator_origins(source: Mapping[str, Any]) -> set[str]:
    if source.get("declaration_kind") == "local_source":
        return {"local"}
    observed = source.get("observed_urls") or ()
    if not isinstance(observed, (list, tuple)):
        observed = ()
    locators = _locators(
        source.get("url") if isinstance(source.get("url"), str) else None,
        final_url=source.get("final_url")
        if isinstance(source.get("final_url"), str)
        else None,
        observed_urls=observed,
    )
    if not locators:
        return {"local"}
    return {source_origin(item) for item in locators}


def source_is_exclusive(source: Mapping[str, Any]) -> bool:
    classes = _locator_origins(source)
    return len(classes) == 1


def tool_call_counts(
    *,
    journal_events: Sequence[Mapping[str, Any]] = (),
    provider_receipts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, int]:
    counts = {name: 0 for name in NATIVE_TOOL_CALL_ORDER}
    found = False
    for event in journal_events:
        if not isinstance(event, Mapping):
            continue
        if event.get("event_type") != "tool_called":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        name = payload.get("tool_name")
        if name in counts:
            counts[name] += 1
            found = True
    if found:
        return counts
    for receipt in provider_receipts:
        if not isinstance(receipt, Mapping):
            continue
        for row in receipt.get("tool_receipts") or []:
            if not isinstance(row, Mapping):
                continue
            name = row.get("tool_name")
            if name in counts:
                counts[name] += 1
    return counts


def _origin_of(source: Mapping[str, Any]) -> str:
    origin = source.get("origin")
    if origin in ORIGIN_CLASSES:
        return origin
    return origin_for_source(source)


def sources_by_id(sources: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    index: dict[str, Mapping[str, Any]] = {}
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        source_id = source.get("source_id")
        if isinstance(source_id, str) and source_id:
            index[source_id] = source
    return index


def discovered_via_nodes(
    source: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    nodes: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    current = source.get("discovered_via")
    while isinstance(current, str) and current and current not in seen:
        seen.add(current)
        node = by_id.get(current)
        if node is None:
            break
        nodes.append(node)
        nxt = node.get("discovered_via")
        current = nxt if isinstance(nxt, str) else None
    return nodes


def claim_origin_sets(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> tuple[set[str], set[str], bool]:
    """Packet origins, chain origins (packet + discovered_via), and retrieved-packet flag."""

    by_id = sources if isinstance(sources, Mapping) else sources_by_id(sources)
    packet_origins: set[str] = set()
    chain_origins: set[str] = set()
    retrieved = False
    for packet in evidence:
        if not isinstance(packet, Mapping) or packet.get("claim_id") != claim_id:
            continue
        raw_id = packet.get("source_id")
        src = by_id.get(str(raw_id)) if raw_id else None
        if src is None:
            continue
        origin = _origin_of(src)
        packet_origins.add(origin)
        chain_origins.add(origin)
        if packet.get("retrieved") is True or src.get("access_state") == "retrieved":
            retrieved = True
        for node in discovered_via_nodes(src, by_id):
            chain_origins.add(_origin_of(node))
    return packet_origins, chain_origins, retrieved


def claim_verification_class(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> str | None:
    packet_origins, chain_origins, _retrieved = claim_origin_sets(
        claim_id, evidence=evidence, sources=sources
    )
    has_web_packet = "web" in packet_origins
    has_x = "x" in packet_origins or "x" in chain_origins
    if has_x and has_web_packet:
        return "x_verified_web"
    if has_x:
        return "only_x"
    if has_web_packet:
        return "only_web"
    return None


def summarize_sources_by_origin(
    sources: Sequence[Mapping[str, Any]],
    tool_calls: Mapping[str, int] | None = None,
    *,
    evidence: Sequence[Mapping[str, Any]] = (),
    claims: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        origin: {
            "retained": 0,
            "exclusive": 0,
            "leads": 0,
            "verified_via": 0,
            "supporting_claims": 0,
        }
        for origin in ORIGIN_CLASSES
    }
    counts = {name: int((tool_calls or {}).get(name) or 0) for name in NATIVE_TOOL_CALL_ORDER}
    summary["tool_calls"] = counts
    by_id = sources_by_id(sources)
    lead_ids: dict[str, set[str]] = {origin: set() for origin in ORIGIN_CLASSES}
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        origin = _origin_of(source)
        source_id = source.get("source_id")
        if source.get("kind") in DISCOVERY_KINDS and isinstance(source_id, str):
            lead_ids[origin].add(source_id)
        via = source.get("discovered_via")
        if isinstance(via, str) and via in by_id:
            via_origin = _origin_of(by_id[via])
            if via_origin in ORIGIN_CLASSES:
                lead_ids[via_origin].add(via)
        if source.get("access_state") != "retrieved":
            continue
        summary[origin]["retained"] += 1
        if source_is_exclusive(source):
            summary[origin]["exclusive"] += 1
        seen_via: set[str] = set()
        for node in discovered_via_nodes(source, by_id):
            via_origin = _origin_of(node)
            if via_origin == origin or via_origin not in ORIGIN_CLASSES:
                continue
            if via_origin in seen_via:
                continue
            seen_via.add(via_origin)
            summary[via_origin]["verified_via"] += 1
    for origin, ids in lead_ids.items():
        summary[origin]["leads"] = len(ids)
    claim_rows = [
        row
        for row in claims
        if isinstance(row, Mapping) and isinstance(row.get("claim_id"), str)
    ]
    if not claim_rows:
        seen_ids: set[str] = set()
        for packet in evidence:
            if not isinstance(packet, Mapping):
                continue
            claim_id = packet.get("claim_id")
            if isinstance(claim_id, str) and claim_id not in seen_ids:
                seen_ids.add(claim_id)
                claim_rows.append({"claim_id": claim_id})
    for claim in claim_rows:
        claim_id = str(claim["claim_id"])
        _packet_origins, chain_origins, retrieved = claim_origin_sets(
            claim_id, evidence=evidence, sources=by_id
        )
        if not retrieved:
            continue
        for origin in chain_origins:
            if origin in ORIGIN_CLASSES:
                summary[origin]["supporting_claims"] += 1
    return summary


def annotate_source_origins(sources: Sequence[Mapping[str, Any]]) -> None:
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        if source.get("origin") in ORIGIN_CLASSES:
            continue
        source["origin"] = origin_for_source(source)  # type: ignore[index]


def annotate_coverage_origins(coverage: Sequence[Mapping[str, Any]]) -> None:
    for row in coverage:
        if not isinstance(row, Mapping):
            continue
        if row.get("origin") in ORIGIN_CLASSES:
            continue
        row["origin"] = origin_for_coverage_row(row)  # type: ignore[index]
