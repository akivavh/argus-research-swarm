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


def summarize_sources_by_origin(
    sources: Sequence[Mapping[str, Any]],
    tool_calls: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        origin: {"retained": 0, "exclusive": 0} for origin in ORIGIN_CLASSES
    }
    counts = {name: int((tool_calls or {}).get(name) or 0) for name in NATIVE_TOOL_CALL_ORDER}
    summary["tool_calls"] = counts
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        if source.get("access_state") != "retrieved":
            continue
        origin = source.get("origin")
        if origin not in ORIGIN_CLASSES:
            origin = origin_for_source(source)
        summary[origin]["retained"] += 1
        if source_is_exclusive(source):
            summary[origin]["exclusive"] += 1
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
