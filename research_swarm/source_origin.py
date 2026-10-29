"""Host class of a retained source: x, web, or local.

Derived from locators the run already stored. x.com, twitter.com, and t.co
(including a resolved t.co final URL) are `x`, and so are the X mirrors lenses
read posts through, such as api.fxtwitter.com (#277). Owner-provided local
files are `local`. Everything else with an HTTP(S) locator is `web`.

Lineage and evidence quality are separate readings of the same graph.
`discovery_origin` says which host class a claim came from; `verification_class`
says what the retained evidence actually does for it. Only a packet that was
retrieved, cited against a retained artifact, not rejected, and related to the
claim as support can verify it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit


X_HOSTS = frozenset(
    {"x.com", "twitter.com", "t.co", "fxtwitter.com", "vxtwitter.com", "fixupx.com"}
)
ORIGIN_CLASSES = ("x", "web", "local")
NATIVE_TOOL_CALL_ORDER = ("XSearch", "WebSearch", "WebFetch")
DISCOVERY_KINDS = frozenset({"lead", "signal", "echo"})
VERIFICATION_CLASSES = ("only_x", "x_verified_web", "only_web")
SUPPORTING_RELATIONS = frozenset({"supports"})
CONTRADICTING_RELATIONS = frozenset({"contradicts"})
NON_VERIFYING_DISPOSITIONS = frozenset({"reject"})
DECISIVE_DISPOSITIONS = frozenset({"adopt", "reject"})
CLAIM_BASIS_LEDGER = "ledger"
CLAIM_BASIS_PUBLISHED = "published_contract"
CLAIM_CONTRIBUTION_KEYS = ("supporting_claims", "contradicting_claims")
ORIGIN_CONTRIBUTION_KEYS = (
    "retained",
    "single_origin",
    "leads",
    "verified_via",
    *CLAIM_CONTRIBUTION_KEYS,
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


def source_is_single_origin(source: Mapping[str, Any]) -> bool:
    """True when every locator of the source is the same host class."""

    classes = _locator_origins(source)
    return len(classes) == 1


def canonical_measurement_url(url: str) -> str:
    """Normalize an HTTP URL the way sealed width tables already measure it."""

    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, parts.query, "")
    )


def _source_http_url(source: Mapping[str, Any]) -> str | None:
    if source.get("declaration_kind") == "local_source":
        return None
    candidates: list[Any] = []
    url = source.get("url")
    if isinstance(url, str):
        candidates.append(url)
    observed = source.get("observed_urls") or ()
    if isinstance(observed, (list, tuple)):
        candidates.extend(observed)
    for item in candidates:
        if isinstance(item, str) and item.startswith(("http://", "https://")):
            return canonical_measurement_url(item)
    return None


def web_url_discovery_metrics(sources: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Lens exclusivity from ``discovered_by``. Unknown attribution is not exclusive."""

    url_members: dict[str, set[str]] = defaultdict(set)
    unique: set[str] = set()
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        url = _source_http_url(source)
        if not url:
            continue
        unique.add(url)
        discovered = source.get("discovered_by")
        if not isinstance(discovered, (list, tuple)):
            continue
        for member in discovered:
            if isinstance(member, str) and member.strip():
                url_members[url].add(member.strip())
    exclusive = sorted(
        url for url, members in url_members.items() if len(members) == 1
    )
    shared = sorted(url for url, members in url_members.items() if len(members) >= 2)
    return {
        "n_web_unique": len(unique),
        "n_web_exclusive": len(exclusive),
        "shared_urls": len(shared),
        "unique_urls": sorted(unique),
        "exclusive_urls": exclusive,
        "shared_url_list": shared,
    }


def paired_url_exclusivity(
    left_urls: Sequence[str],
    right_urls: Sequence[str],
) -> dict[str, Any]:
    """Cross-arm URL presence: two explicit run-set unions, not member attribution."""

    left = {canonical_measurement_url(url) for url in left_urls}
    left.discard("")
    right = {canonical_measurement_url(url) for url in right_urls}
    right.discard("")
    left_only = sorted(left - right)
    right_only = sorted(right - left)
    shared = sorted(left & right)
    return {
        "schema_version": "paired-url-exclusivity.v1",
        "n_left_only": len(left_only),
        "n_right_only": len(right_only),
        "n_shared": len(shared),
        "left_only": left_only,
        "right_only": right_only,
        "shared": shared,
    }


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


def packet_relation(packet: Mapping[str, Any]) -> str:
    value = packet.get("evidence_relation")
    if not isinstance(value, str):
        value = packet.get("relation")
    return value.casefold() if isinstance(value, str) else ""


def packet_disposition(packet: Mapping[str, Any]) -> str:
    value = packet.get("disposition")
    return value.casefold() if isinstance(value, str) else ""


def packet_is_retrieved(
    packet: Mapping[str, Any], source: Mapping[str, Any] | None
) -> bool:
    if packet.get("retrieved") is True:
        return True
    return source is not None and source.get("access_state") == "retrieved"


def packet_citation_is_bound(packet: Mapping[str, Any]) -> bool:
    """A citation counts only when it names the retained artifact it read."""

    citation = packet.get("citation")
    if not isinstance(citation, Mapping):
        return False
    digest = citation.get("artifact_sha256")
    return isinstance(digest, str) and bool(digest.strip())


def packet_supports_claim(
    packet: Mapping[str, Any], source: Mapping[str, Any] | None
) -> bool:
    """Retrieved, cited to a retained artifact, not rejected, relation supports."""

    return (
        packet_relation(packet) in SUPPORTING_RELATIONS
        and packet_is_retrieved(packet, source)
        and packet_citation_is_bound(packet)
        and packet_disposition(packet) not in NON_VERIFYING_DISPOSITIONS
    )


def packet_contradicts_claim(
    packet: Mapping[str, Any], source: Mapping[str, Any] | None
) -> bool:
    return (
        packet_relation(packet) in CONTRADICTING_RELATIONS
        and packet_is_retrieved(packet, source)
        and packet_citation_is_bound(packet)
    )


@dataclass(frozen=True)
class ClaimEvidenceProfile:
    """Lineage sets and evidence-quality sets for one claim."""

    packet_origins: frozenset[str]
    chain_origins: frozenset[str]
    retrieved: bool
    supporting_packet_origins: frozenset[str]
    supporting_origins: frozenset[str]
    contradicting_packet_origins: frozenset[str]
    contradicting_origins: frozenset[str]


def claim_evidence_profile(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> ClaimEvidenceProfile:
    by_id = sources if isinstance(sources, Mapping) else sources_by_id(sources)
    packet_origins: set[str] = set()
    chain_origins: set[str] = set()
    supporting_packet_origins: set[str] = set()
    supporting_origins: set[str] = set()
    contradicting_packet_origins: set[str] = set()
    contradicting_origins: set[str] = set()
    retrieved = False
    for packet in evidence:
        if not isinstance(packet, Mapping) or packet.get("claim_id") != claim_id:
            continue
        raw_id = packet.get("source_id")
        src = by_id.get(str(raw_id)) if raw_id else None
        if src is None:
            continue
        origin = _origin_of(src)
        lineage = {origin} | {
            _origin_of(node) for node in discovered_via_nodes(src, by_id)
        }
        packet_origins.add(origin)
        chain_origins |= lineage
        if packet_is_retrieved(packet, src):
            retrieved = True
        if packet_supports_claim(packet, src):
            supporting_packet_origins.add(origin)
            supporting_origins |= lineage
        elif packet_contradicts_claim(packet, src):
            contradicting_packet_origins.add(origin)
            contradicting_origins |= lineage
    return ClaimEvidenceProfile(
        packet_origins=frozenset(packet_origins),
        chain_origins=frozenset(chain_origins),
        retrieved=retrieved,
        supporting_packet_origins=frozenset(supporting_packet_origins),
        supporting_origins=frozenset(supporting_origins),
        contradicting_packet_origins=frozenset(contradicting_packet_origins),
        contradicting_origins=frozenset(contradicting_origins),
    )


def claim_origin_sets(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> tuple[set[str], set[str], bool]:
    """Packet origins, chain origins (packet + discovered_via), and retrieved-packet flag."""

    profile = claim_evidence_profile(claim_id, evidence=evidence, sources=sources)
    return set(profile.packet_origins), set(profile.chain_origins), profile.retrieved


def discovery_origin_from_profile(profile: ClaimEvidenceProfile) -> str | None:
    """Host class the claim was discovered through, x before web before local."""

    for origin in ORIGIN_CLASSES:
        if origin in profile.chain_origins:
            return origin
    return None


def verification_class_from_profile(profile: ClaimEvidenceProfile) -> str | None:
    """What the retained evidence does for the claim, not where it came from."""

    if "x" in profile.chain_origins:
        if "web" in profile.supporting_packet_origins:
            return "x_verified_web"
        return "only_x"
    if "web" in profile.supporting_packet_origins:
        return "only_web"
    return None


def claim_discovery_origin(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> str | None:
    return discovery_origin_from_profile(
        claim_evidence_profile(claim_id, evidence=evidence, sources=sources)
    )


def claim_verification_class(
    claim_id: str,
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> str | None:
    return verification_class_from_profile(
        claim_evidence_profile(claim_id, evidence=evidence, sources=sources)
    )


def _claim_ids(
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for row in claims:
        if not isinstance(row, Mapping):
            continue
        claim_id = row.get("claim_id")
        if isinstance(claim_id, str) and claim_id and claim_id not in seen:
            seen.add(claim_id)
            ordered.append(claim_id)
    if ordered:
        return ordered
    for packet in evidence:
        if not isinstance(packet, Mapping):
            continue
        claim_id = packet.get("claim_id")
        if isinstance(claim_id, str) and claim_id and claim_id not in seen:
            seen.add(claim_id)
            ordered.append(claim_id)
    return ordered


def claim_origin_contributions(
    claims: Sequence[Mapping[str, Any]],
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Supporting and contradicting claim counts per origin, counted apart."""

    by_id = sources if isinstance(sources, Mapping) else sources_by_id(sources)
    counters = {
        origin: {key: 0 for key in CLAIM_CONTRIBUTION_KEYS}
        for origin in ORIGIN_CLASSES
    }
    for claim_id in _claim_ids(claims, evidence):
        profile = claim_evidence_profile(claim_id, evidence=evidence, sources=by_id)
        for origin in profile.supporting_origins:
            if origin in ORIGIN_CLASSES:
                counters[origin]["supporting_claims"] += 1
        for origin in profile.contradicting_origins:
            if origin in ORIGIN_CLASSES:
                counters[origin]["contradicting_claims"] += 1
    return counters


def with_published_claim_contributions(
    summary: Mapping[str, Any],
    *,
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Restate the claim counters over the claims a run actually published."""

    updated: dict[str, Any] = {
        key: (dict(value) if isinstance(value, Mapping) else value)
        for key, value in summary.items()
    }
    for origin, counters in claim_origin_contributions(
        claims, evidence=evidence, sources=sources
    ).items():
        row = updated.get(origin)
        if isinstance(row, dict):
            row.update(counters)
        else:
            updated[origin] = dict(counters)
    updated["claims_basis"] = CLAIM_BASIS_PUBLISHED
    return updated


def summarize_sources_by_origin(
    sources: Sequence[Mapping[str, Any]],
    tool_calls: Mapping[str, int] | None = None,
    *,
    evidence: Sequence[Mapping[str, Any]] = (),
    claims: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        origin: {key: 0 for key in ORIGIN_CONTRIBUTION_KEYS}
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
        if source_is_single_origin(source):
            summary[origin]["single_origin"] += 1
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
    for origin, counters in claim_origin_contributions(
        claims, evidence=evidence, sources=by_id
    ).items():
        summary[origin].update(counters)
    summary["claims_basis"] = CLAIM_BASIS_LEDGER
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
