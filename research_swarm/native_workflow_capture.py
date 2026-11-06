"""Host capture of native citation leads through the existing fetch/retention seam."""

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import html
from html.parser import HTMLParser
import re
from typing import Any

from markdown_it import MarkdownIt

from .contracts.policy import PolicyViolation, canonical_url
from .native_workflow import NativeCandidateProjection
from .provider import ArtifactFetchError, ProviderArtifact, ProviderError, WorkerOutput, _validate_local_source_documents


@dataclass(frozen=True)
class NativeCitationCapture:
    output: WorkerOutput
    artifacts: tuple[ProviderArtifact, ...]
    url_dispositions: tuple[dict[str, Any], ...]
    non_http_dispositions: tuple[dict[str, Any], ...] = ()


def _bare_urls(text: str) -> list[str]:
    rows = []
    for match in re.finditer(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"'`]+", text):
        value = html.unescape(match.group()).rstrip(".,;:!")
        for close, opening in ((")", "("), ("]", "["), ("}", "{")):
            while value.endswith(close) and value.count(close) > value.count(opening):
                value = value[:-1].rstrip(".,;:!")
        rows.append(value)
    return rows


def _report_urls(report: str) -> list[tuple[str, None]]:
    """Use CommonMark and HTML parsers for destinations; scan plain text too.

    Preserve citation occurrences and fragment variants for later canonical
    grouping. These are capture leads, not proof of a supported proposition.
    """
    urls: list[str] = []

    class Links(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            urls.extend(value for key, value in attrs if key in {"href", "src"} and value)

        def handle_data(self, data: str) -> None:
            urls.extend(_bare_urls(data))

    parser = Links()

    def visit(tokens: Any) -> None:
        link_depth = 0
        for token in tokens:
            if token.type == "link_open":
                urls.append(token.attrGet("href") or "")
                link_depth += 1
            elif token.type == "link_close":
                link_depth -= 1
            elif token.type == "image":
                urls.append(token.attrGet("src") or "")
            elif token.type in {"html_inline", "html_block"}:
                parser.feed(token.content)
            elif token.children:
                visit(token.children)
            elif not link_depth and token.type in {"text", "code_inline", "code_block", "fence"}:
                urls.extend(_bare_urls(token.content))

    visit(MarkdownIt("commonmark").parse(report))
    parser.close()
    return [(url, None) for url in urls if url]


def capture_native_citations(
    projection: NativeCandidateProjection,
    report: str,
    *,
    fetcher: Callable[[ProviderArtifact], ProviderArtifact],
    observed_at: str,
    local_source_documents: Sequence[Mapping[str, Any]] = (),
) -> NativeCitationCapture:
    _validate_local_source_documents(local_source_documents)
    output = deepcopy(projection.worker_output.to_dict())
    originals: list[tuple[str, str, int | None]] = []
    for kind, rows in (("research", projection.provenance["candidates"]),
                       ("verifier", projection.provenance["verdicts"].values())):
        for row in rows:
            locator = row.get("source_locator")
            if isinstance(locator, str) and locator.strip():
                originals.append((locator, kind, None))
    originals.extend((url, "report", offset) for url, offset in _report_urls(report))
    grouped: dict[str, list[dict[str, Any]]] = {}
    invalid: dict[str, list[dict[str, Any]]] = {}
    non_http: dict[str, list[dict[str, Any]]] = {}
    for raw, origin, offset in originals:
        occurrence = {"locator": raw, "origin": origin, "offset": offset}
        if not raw.startswith(("http://", "https://")):
            non_http.setdefault(raw, []).append(occurrence)
            continue
        try:
            url = canonical_url(raw)
        except (PolicyViolation, ValueError):
            invalid.setdefault(raw, []).append(occurrence)
        else:
            grouped.setdefault(url, []).append(occurrence)

    sources: dict[str, list[dict[str, Any]]] = {}
    for source in output["sources"]:
        sources.setdefault(canonical_url(source["url"]), []).append(source)
    artifacts: list[ProviderArtifact] = []
    dispositions: list[dict[str, Any]] = []
    for url, occurrences in sorted(grouped.items()):
        if url not in sources:
            source_id = "native-report-" + hashlib.sha256(url.encode()).hexdigest()[:24]
            source = {"source_id": source_id, "parent_source_id": None, "kind": "lead",
                      "url": url, "title": url, "publisher": "", "authority": "none",
                      "scope": "about_source_content", "observed_at": observed_at,
                      "access_state": "proposed", "exact_gap": "Native citation requires retained origin bytes and applicability validation."}
            output["sources"].append(source)
            sources[url] = [source]
        source = sources[url][0]
        row = {"url": url, "occurrences": occurrences,
               "source_ids": [s["source_id"] for s in sources[url]], "capture_method": "host_fetch"}
        # Bound to the retained native report/journal citation inventory, not
        # to a fabricated native WebFetch call. HostSourceFetcher supplies the
        # independent origin-body proof; native search/fetch counts stay separate.
        lead = ProviderArtifact(source_id=source["source_id"], url=url,
                                media_type="application/octet-stream", raw_bytes=b"",
                                tool_name="HostFetch", trace_verified=True,
                                payload_kind="native_citation_lead")
        try:
            got = fetcher(lead)
        except ArtifactFetchError as exc:
            row.update(state="inaccessible", cause=f"{exc.code}: {exc}")
            for item in sources[url]:
                item.update(access_state="inaccessible", exact_gap=row["cause"])
        else:
            if (not isinstance(got, ProviderArtifact) or not got.raw_http_response_verified
                or got.source_id != lead.source_id or canonical_url(got.url) != url):
                raise ProviderError("NATIVE_ORIGIN_UNVERIFIED", "native citation capture lacks bound origin bytes")
            got = replace(got, tool_name="HostFetch", trace_verified=True,
                          tool_call_id=None, tool_result_sha256=None)
            artifacts.append(got)
            row.update(state="retained", raw_sha256=hashlib.sha256(got.raw_bytes).hexdigest(),
                       bytes=len(got.raw_bytes), final_url=got.final_url or got.url,
                       origin_bytes_verified=True)
            for item in sources[url]:
                item["access_state"] = "retrieved"
        dispositions.append(row)
    for url, occurrences in sorted(invalid.items()):
        dispositions.append({"url": url, "occurrences": occurrences, "source_ids": [],
                             "state": "inaccessible", "cause": "INVALID_CITED_URL: not a valid HTTP locator"})
    documents = {row["source_id"]: row for row in local_source_documents}
    non_http_rows = []
    for locator, occurrences in sorted(non_http.items()):
        row: dict[str, Any] = {"locator": locator, "occurrences": occurrences}
        if locator in documents:
            row.update(state="supplied_source", source_id=locator,
                       content_sha256=documents[locator]["content_sha256"], capture_method="declared_local_source")
        else:
            row.update(state="inaccessible", cause="UNBOUND_NATIVE_LOCATOR: no declared source binding; untrusted paths are never opened")
        non_http_rows.append(row)
    output["stop_reason"] = "Native workflow candidates remain pending after host citation capture."
    return NativeCitationCapture(WorkerOutput.from_mapping(output), tuple(artifacts), tuple(dispositions), tuple(non_http_rows))
