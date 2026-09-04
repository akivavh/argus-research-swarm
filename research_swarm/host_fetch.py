"""Fail-closed host capture of origin bytes for provider-discovered URLs.

Grok's trace proves which URL WebFetch used, but its tool result is rendered
text rather than the origin HTTP response.  This module performs a second,
host-owned retrieval so decisive evidence can be cited against immutable raw
bytes.  Redirects, DNS answers and the connected peer are checked at every
hop; private-network destinations and credentials are never followed.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from typing import Any, Callable, Iterable

from .provider import ArtifactFetchError, ProviderArtifact

# Worker-facing cap for a single fetch body. Distinct from the 32 MiB host
# read ceiling on local sources and from HostSourceFetcher.max_bytes (origin
# retention). Grok CLI delivers native WebFetch results to the model without
# a host hop and has no payload-cap flag (grok --help / [toolset.web_fetch],
# 2026-09-04). This projection is the worker-visible shape of host-mediated
# fetch text: head + TRUNCATED + section hint. Origin bytes stay whole.
DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES = 200 * 1024
MIN_WEB_FETCH_PAYLOAD_CAP_BYTES = 64
MAX_WEB_FETCH_PAYLOAD_CAP_BYTES = 4 * 1024 * 1024
WEB_FETCH_TRUNCATED_MARKER = "TRUNCATED"
WEB_FETCH_TRUNCATED_HINT = (
    "Fetch by section or URL fragment, or WebSearch the specific clause. "
    "Do not WebFetch this URL in full again."
)


def _utf8_head(text: str, cap_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= cap_bytes:
        return text
    clipped = encoded[:cap_bytes]
    while clipped:
        try:
            return clipped.decode("utf-8")
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return ""


def project_web_fetch_payload_for_worker(text: str, cap_bytes: int) -> str:
    """Return the worker-facing fetch body, truncated at cap_bytes of UTF-8.

    The host retains the full origin separately. Callers that mediate a fetch
    (HostSourceFetcher origin text, prompt-injected fetch bodies) must use
    this projection rather than the raw payload.
    """

    if cap_bytes <= 0:
        raise ValueError("cap_bytes must be positive")
    encoded = text.encode("utf-8")
    if len(encoded) <= cap_bytes:
        return text
    head = _utf8_head(text, cap_bytes)
    return (
        f"{head}\n{WEB_FETCH_TRUNCATED_MARKER}\n{WEB_FETCH_TRUNCATED_HINT}\n"
    )


_SUPPORTED_MEDIA = frozenset(
    {
        "application/json",
        "application/ld+json",
        "application/pdf",
        "application/xml",
        "application/xhtml+xml",
    }
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        request: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _open_no_redirect(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    ).open(request, timeout=timeout)


def _default_resolve(host: str, port: int) -> Iterable[str]:
    return {
        row[4][0]
        for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    }


def _peer_ip(response: Any) -> str | None:
    explicit = getattr(response, "peer_ip", None)
    if isinstance(explicit, str):
        return explicit
    try:
        return str(response.fp.raw._sock.getpeername()[0])
    except (AttributeError, IndexError, OSError, TypeError):
        return None


def _sniff_xml_media(raw: bytes) -> bool:
    head = raw.lstrip()[:64]
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    return (
        head.startswith(b"<?xml")
        or head.startswith(b"<article")
        or head.startswith(b"<pmc-articleset")
    )


def _media_type(header: str | None, raw: bytes) -> str:
    declared = (header or "").strip()
    base = declared.partition(";")[0].strip().casefold()
    if not base and raw.startswith(b"%PDF-"):
        return "application/pdf"
    if not base and _sniff_xml_media(raw):
        return "application/xml"
    if base.startswith("text/") or base in _SUPPORTED_MEDIA:
        return declared or base
    raise ArtifactFetchError(
        "HOST_FETCH_UNSUPPORTED_MEDIA",
        f"origin media type {base or 'missing'} cannot be canonically retained",
        coverage_state="inaccessible",
        actionable=True,
    )


_HTML_MEDIA = frozenset({"text/html", "application/xhtml+xml"})
_META_REFRESH_HTTP_EQUIV_FIRST = re.compile(
    rb"""<meta\b[^>]*http-equiv\s*=\s*["']refresh["'][^>]*content\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE | re.DOTALL,
)
_META_REFRESH_CONTENT_FIRST = re.compile(
    rb"""<meta\b[^>]*content\s*=\s*["']([^"']+)["'][^>]*http-equiv\s*=\s*["']refresh["']""",
    re.IGNORECASE | re.DOTALL,
)


def _parse_refresh_content(value: str) -> str | None:
    text = value.strip()
    delay_text, separator, rest = text.partition(";")
    if not separator:
        if text.casefold().startswith(("http://", "https://")):
            return text.strip().strip("'\"")
        return None
    try:
        seconds = float(delay_text.strip() or "0")
    except ValueError:
        return None
    if seconds > 2:
        return None
    rest = rest.strip()
    if rest[:4].casefold() == "url=":
        rest = rest[4:].strip()
    rest = rest.strip().strip("'\"")
    return rest or None


def _header_refresh_url(headers: Any) -> str | None:
    raw = headers.get("Refresh") or headers.get("refresh")
    if not raw:
        return None
    return _parse_refresh_content(str(raw))


def _meta_refresh_url(raw: bytes) -> str | None:
    sample = raw[:8192]
    match = _META_REFRESH_HTTP_EQUIV_FIRST.search(sample) or (
        _META_REFRESH_CONTENT_FIRST.search(sample)
    )
    if match is None:
        return None
    return _parse_refresh_content(match.group(1).decode("ascii", "replace"))


def _http_redirect_target(headers: Any, current: str) -> str | None:
    location = headers.get("Location")
    candidate = location or _header_refresh_url(headers)
    if not candidate:
        return None
    nxt = _canonical_url(urllib.parse.urljoin(current, candidate))
    if nxt == current:
        return None
    return nxt


def _content_redirect_target(
    *,
    headers: Any,
    media_type: str,
    raw: bytes,
    current: str,
) -> str | None:
    candidate = _header_refresh_url(headers)
    if candidate is None:
        base = media_type.partition(";")[0].strip().casefold()
        if base in _HTML_MEDIA:
            candidate = _meta_refresh_url(raw)
    if not candidate:
        return None
    nxt = _canonical_url(urllib.parse.urljoin(current, candidate))
    if nxt == current:
        return None
    return nxt


def _canonical_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise ArtifactFetchError(
            "HOST_FETCH_INVALID_URL",
            "source URL is malformed",
            coverage_state="excluded",
            actionable=False,
        ) from exc
    if (
        parsed.scheme.casefold() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ArtifactFetchError(
            "HOST_FETCH_INVALID_URL",
            "only credential-free absolute HTTP(S) URLs may be retrieved",
            coverage_state="excluded",
            actionable=False,
        )
    host = parsed.hostname.casefold()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default = 443 if parsed.scheme.casefold() == "https" else 80
    netloc = host if port in {None, default} else f"{host}:{port}"
    return urllib.parse.urlunsplit(
        (parsed.scheme.casefold(), netloc, parsed.path or "/", parsed.query, "")
    )


_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
_PMC_RE = re.compile(r"\bPMC(\d+)\b", re.IGNORECASE)
_PMID_RE = re.compile(
    r"(?:pubmed\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pubmed|"
    r"europepmc\.org/article/med)/(\d+)",
    re.IGNORECASE,
)
_PII_RE = re.compile(r"S\d{4}-\d{4}\(\d{2}\)[A-Z0-9]+(?:-[A-Z0-9]+)?")
_CITATION_DOI = re.compile(
    rb"""(?:citation_doi|DC\.Identifier|dc\.identifier)[^>]*content=["'](10\.\d{4,9}/[^"']+)["']""",
    re.IGNORECASE,
)
_CITATION_DOI_CONTENT_FIRST = re.compile(
    rb"""content=["'](10\.\d{4,9}/[^"']+)["'][^>]*(?:citation_doi|DC\.Identifier|dc\.identifier)""",
    re.IGNORECASE,
)
_NATURE_ARTICLE_RE = re.compile(
    r"(?:^|//)(?:www\.)?nature\.com/articles/([^/?#]+)",
    re.IGNORECASE,
)
_OUP_ARTICLE_RE = re.compile(
    r"(?:^|//)(?:www\.)?academic\.oup\.com/([^/]+)/article(?:-abstract|-pdf)?/"
    r"(?:\d+/)?(?:\d+/)?([A-Za-z]{2,}\d+)",
    re.IGNORECASE,
)
_MDPI_ARTICLE_RE = re.compile(
    r"(?:^|//)(?:www\.)?mdpi\.com/(\d{4}-\d{4})/(\d+)/(\d+)/(\d+)",
    re.IGNORECASE,
)
_OA_PMC_RE = re.compile(
    r"(?:pmc\.ncbi\.nlm\.nih\.gov|(?:www\.)?ncbi\.nlm\.nih\.gov/pmc|"
    r"europepmc\.org)/articles/(?:PMC)?(\d+)",
    re.IGNORECASE,
)
_PAPER_HOST_SUFFIXES = (
    "doi.org",
    "dx.doi.org",
    "pubmed.ncbi.nlm.nih.gov",
    "pmc.ncbi.nlm.nih.gov",
    "gimjournal.org",
    "academic.oup.com",
    "nature.com",
    "link.springer.com",
    "biorxiv.org",
    "nejm.org",
    "cell.com",
    "jmdjournal.org",
    "cshlp.org",
    "sciencedirect.com",
    "onlinelibrary.wiley.com",
    "biomedcentral.com",
    "europepmc.org",
    "mdpi.com",
)
_DEFAULT_UNPAYWALL_EMAIL = "research-swarm@users.noreply.github.com"


def _host_matches(host: str, marker: str) -> bool:
    return host == marker or host.endswith("." + marker)


def _looks_like_paper_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    if any(_host_matches(host, marker) for marker in _PAPER_HOST_SUFFIXES):
        return True
    if host.endswith("ncbi.nlm.nih.gov") and (
        "/pmc/" in path or "/pubmed/" in path
    ):
        return True
    if "/doi/" in path:
        return True
    return bool(_DOI_RE.search(url) or _PMC_RE.search(url) or _PMID_RE.search(url))


def _citation_doi(error_body: bytes) -> str | None:
    if not error_body:
        return None
    cited = _CITATION_DOI.search(error_body) or _CITATION_DOI_CONTENT_FIRST.search(
        error_body
    )
    if cited is None:
        return None
    return cited.group(1).decode("ascii", "replace").rstrip(").,;")


def _doi_from_publisher_url(url: str) -> str | None:
    decoded = urllib.parse.unquote(url)
    match = _NATURE_ARTICLE_RE.search(decoded)
    if match is not None:
        article_id = match.group(1).removesuffix(".pdf").strip()
        if article_id and not article_id.casefold().startswith("10."):
            return f"10.1038/{article_id}"
    match = _OUP_ARTICLE_RE.search(decoded)
    if match is not None:
        return f"10.1093/{match.group(1)}/{match.group(2)}"
    return None


def _publisher_pdf_urls(url: str, doi: str | None) -> tuple[str, ...]:
    article_id = None
    if doi and doi.casefold().startswith("10.1038/"):
        article_id = doi.split("/", 1)[1].removesuffix(".pdf").strip()
    if not article_id:
        match = _NATURE_ARTICLE_RE.search(urllib.parse.unquote(url))
        if match is not None:
            article_id = match.group(1).removesuffix(".pdf").strip()
    if not article_id or article_id.casefold().startswith("10."):
        return ()
    pdf = f"https://www.nature.com/articles/{article_id}.pdf"
    try:
        if _canonical_url(pdf) == _canonical_url(url):
            return ()
    except ArtifactFetchError:
        return ()
    return (pdf,)


def _mdpi_parts(url: str) -> tuple[str, str, str, str] | None:
    match = _MDPI_ARTICLE_RE.search(urllib.parse.unquote(url))
    if match is None:
        return None
    return match.group(1), match.group(2), match.group(3), match.group(4)


def _paper_ids(
    url: str, error_body: bytes = b""
) -> tuple[str | None, str | None, str | None]:
    decoded = urllib.parse.unquote(url)
    extra = error_body.decode("utf-8", "replace") if error_body else ""
    haystack = f"{decoded}\n{extra}"
    url_doi = None
    match = _DOI_RE.search(decoded)
    if match is not None:
        url_doi = match.group(0).rstrip(").,;")
    if url_doi is None:
        url_doi = _doi_from_publisher_url(decoded)
    cited = _citation_doi(error_body)
    if url_doi is not None:
        doi = url_doi
    elif cited is not None:
        doi = cited
    elif extra:
        match = _DOI_RE.search(extra)
        doi = match.group(0).rstrip(").,;") if match is not None else None
    else:
        doi = None
    # Cookie-wall HTML cites other papers.  Gap notes do not.  When the
    # requested URL already names this paper's DOI, do not steal a PMC/PMID
    # from cited work in the HTML body.
    head = error_body[:4096].lower()
    body_is_html = bool(error_body) and (
        b"<html" in head or b"<meta" in head or extra.lstrip().startswith("<")
    )
    id_haystack = decoded if (doi and body_is_html) else haystack
    pmcid = None
    match = _PMC_RE.search(id_haystack)
    if match is not None:
        pmcid = f"PMC{match.group(1)}"
    pmid = None
    match = _PMID_RE.search(id_haystack)
    if match is not None:
        pmid = match.group(1)
    return doi, pmcid, pmid


def _elsevier_pii(url: str, error_body: bytes = b"") -> str | None:
    haystack = urllib.parse.unquote(url)
    if error_body:
        haystack = f"{haystack}\n{error_body.decode('utf-8', 'replace')}"
    match = _PII_RE.search(haystack)
    return match.group(0) if match is not None else None


def _seed_oa_url(url: str, notes: str = "") -> str:
    """Prefer a Europe PMC article URL when notes already name a PMCID."""

    _doi, pmcid, _pmid = _paper_ids(url, notes.encode("utf-8", "replace"))
    if pmcid:
        return f"https://europepmc.org/articles/{pmcid}"
    if _doi and _DOI_RE.search(urllib.parse.unquote(url)) is None:
        return f"https://doi.org/{_doi}"
    return url


def _is_blocked_oa_host(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").casefold()
    return "sci-hub" in host


def _unpaywall_email() -> str:
    return os.environ.get("PAPER_SEARCH_MCP_UNPAYWALL_EMAIL", "").strip() or (
        _DEFAULT_UNPAYWALL_EMAIL
    )


def _unpaywall_request_url(doi: str) -> str:
    return (
        "https://api.unpaywall.org/v2/"
        + urllib.parse.quote(doi)
        + "?email="
        + urllib.parse.quote(_unpaywall_email())
    )


def _unpaywall_locations(raw: bytes) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    locations: list[dict[str, Any]] = []
    best = data.get("best_oa_location")
    if isinstance(best, dict):
        locations.append(best)
    extra = data.get("oa_locations")
    if isinstance(extra, list):
        locations.extend(item for item in extra if isinstance(item, dict))
    return locations


def _oa_pdf_rank(url: str, host_type: str | None) -> int:
    host = (urllib.parse.urlsplit(url).hostname or "").casefold()
    path = (urllib.parse.urlsplit(url).path or "").casefold()
    if (
        "pmc.ncbi.nlm.nih.gov" in host
        or "europepmc.org" in host
        or "ebi.ac.uk" in host
        or ("ncbi.nlm.nih.gov" in host and "/pmc/" in path)
    ):
        return 0
    if host_type == "repository":
        return 1
    return 2


def _unpaywall_pdf_urls(raw: bytes) -> list[str]:
    ranked: list[tuple[int, str]] = []
    seen: set[str] = set()
    for location in _unpaywall_locations(raw):
        pdf = location.get("url_for_pdf")
        if not isinstance(pdf, str) or not pdf.startswith(("http://", "https://")):
            continue
        if _is_blocked_oa_host(pdf) or pdf in seen:
            continue
        host_type = location.get("host_type")
        ranked.append(
            (
                _oa_pdf_rank(
                    pdf, host_type if isinstance(host_type, str) else None
                ),
                pdf,
            )
        )
        seen.add(pdf)
    ranked.sort(key=lambda item: item[0])
    return [url for _rank, url in ranked]


def _unpaywall_pdf_url(raw: bytes) -> str | None:
    urls = _unpaywall_pdf_urls(raw)
    return urls[0] if urls else None


def _unpaywall_pmcids(raw: bytes) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for location in _unpaywall_locations(raw):
        for key in ("url_for_pdf", "url"):
            value = location.get(key)
            if not isinstance(value, str):
                continue
            match = _OA_PMC_RE.search(value)
            if match is None:
                continue
            pmcid = f"PMC{match.group(1)}"
            if pmcid not in seen:
                seen.add(pmcid)
                found.append(pmcid)
    return found


def _unpaywall_candidates(raw: bytes) -> list[str]:
    urls = list(_unpaywall_pdf_urls(raw))
    seen = set(urls)
    for pmcid in _unpaywall_pmcids(raw):
        for pdf in _europepmc_pdf_urls(pmcid):
            if pdf not in seen:
                seen.add(pdf)
                urls.append(pdf)
    return urls


def _europepmc_query_url(query: str) -> str:
    return (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query="
        + urllib.parse.quote(query)
        + "&format=json&pageSize=1"
    )


def _europepmc_search_url(
    *, doi: str | None = None, pmid: str | None = None, pii: str | None = None
) -> str:
    if doi:
        query = f'DOI:"{doi}"'
    elif pmid:
        query = f"EXT_ID:{pmid} AND SRC:MED"
    elif pii:
        query = f'"{pii}"'
    else:
        raise ValueError("europepmc search needs doi, pmid, or pii")
    return _europepmc_query_url(query)


def _europepmc_mdpi_search_url(
    issn: str, volume: str, issue: str, article: str
) -> str:
    query = (
        f"ISSN:{issn} AND VOLUME:{volume} AND ISSUE:{issue}"
        f" AND (PAGE:{article} OR SPAGE:{article} OR ELLOCATION:{article})"
    )
    return _europepmc_query_url(query)


def _pubmed_pii_search_url(pii: str) -> str:
    return (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
        "?db=pubmed&retmode=json&retmax=1&term="
        + urllib.parse.quote(f"{pii}[PII]")
        + "&tool=research-swarm&email="
        + urllib.parse.quote(_unpaywall_email())
    )


def _pubmed_pmid(raw: bytes) -> str | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    ids = ((data.get("esearchresult") or {}).get("idlist")) or []
    if len(ids) != 1:
        return None
    pmid = str(ids[0])
    return pmid if pmid.isdigit() else None


def _elsevier_pii_year(pii: str) -> int | None:
    match = re.search(r"\((\d{2})\)", pii)
    if match is None:
        return None
    year = int(match.group(1))
    return 2000 + year if year < 70 else 1900 + year


def _record_year_matches_pii(pii: str, record: dict[str, Any]) -> bool:
    expected = _elsevier_pii_year(pii)
    if expected is None:
        return True
    raw_year = record.get("pubYear") or record.get("firstPublicationDate")
    if raw_year is None:
        return True
    try:
        year = int(str(raw_year)[:4])
    except ValueError:
        return True
    return year == expected


def _europepmc_first_result(raw: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    results = ((data.get("resultList") or {}).get("result")) or []
    if not results or not isinstance(results[0], dict):
        return None
    return results[0]


def _europepmc_pmcid(raw: bytes) -> str | None:
    result = _europepmc_first_result(raw)
    if result is None:
        return None
    pmcid = result.get("pmcid")
    if not isinstance(pmcid, str) or not pmcid:
        return None
    return pmcid if pmcid.casefold().startswith("pmc") else f"PMC{pmcid}"


def _europepmc_doi(raw: bytes) -> str | None:
    result = _europepmc_first_result(raw)
    if result is None:
        return None
    doi = result.get("doi")
    if not isinstance(doi, str) or not doi:
        return None
    return doi.rstrip(").,;")


def _europepmc_pdf_urls(pmcid: str) -> tuple[str, ...]:
    ident = pmcid if pmcid.casefold().startswith("pmc") else f"PMC{pmcid}"
    return (
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/{ident}/fullTextXML",
        f"https://europepmc.org/api/getPdf?pmcid={ident}",
        f"https://europepmc.org/articles/{ident}?pdf=render",
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/{ident}/pdf",
        f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={ident}&blobtype=pdf",
    )


def _is_retained_pdf(artifact: ProviderArtifact) -> bool:
    if artifact.raw_bytes.startswith(b"%PDF-"):
        return True
    return "pdf" in (artifact.media_type or "").casefold()


def _is_retained_article(artifact: ProviderArtifact) -> bool:
    if _is_retained_pdf(artifact):
        return True
    raw = artifact.raw_bytes or b""
    head = raw[:4096].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    lowered = head.lower()
    media = (artifact.media_type or "").casefold()
    if "json" in media:
        return False
    if "html" in media and "xml" not in media:
        return False
    if (
        lowered.startswith(b"<!doctype html")
        or lowered.startswith(b"<html")
        or b"<html" in lowered[:200]
    ):
        return False
    xmlish = (
        "xml" in media
        or "nxml" in media
        or head.startswith(b"<?xml")
        or head.startswith(b"<article")
        or head.startswith(b"<pmc-articleset")
    )
    if not xmlish:
        return False
    return b"<article" in lowered


class HostSourceFetcher:
    """Retrieve one trace-bound URL and return verified raw origin bytes."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_bytes: int = 128 * 1024 * 1024,
        max_redirects: int = 5,
        resolver: Callable[[str, int], Iterable[str]] = _default_resolve,
        opener: Callable[[urllib.request.Request, float], Any] = _open_no_redirect,
        allowed_test_hosts: frozenset[str] = frozenset(),
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self._resolver = resolver
        self._opener = opener
        # This exists only for deterministic loopback tests and is never wired
        # by the production service.
        self._allowed_test_hosts = frozenset(host.casefold() for host in allowed_test_hosts)

    def __call__(self, artifact: ProviderArtifact) -> ProviderArtifact:
        return self._retrieve(artifact, allow_oa_fallback=True)

    def _retrieve(
        self,
        artifact: ProviderArtifact,
        *,
        allow_oa_fallback: bool,
    ) -> ProviderArtifact:
        current = _canonical_url(artifact.url)
        requested = current
        for redirect_count in range(self.max_redirects + 1):
            host, port, resolved_addresses = self._validated_target(current)
            request = urllib.request.Request(
                current,
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": "ResearchSwarm-origin-retention/0.1",
                },
            )
            try:
                response = self._opener(request, self.timeout_seconds)
            except urllib.error.HTTPError as exc:
                response = exc
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                if allow_oa_fallback and _looks_like_paper_url(requested):
                    recovered = self._recover_open_access(
                        artifact,
                        requested=requested,
                        error_body=b"",
                    )
                    if recovered is not None:
                        return recovered
                raise ArtifactFetchError(
                    "HOST_FETCH_TRANSPORT_FAILED",
                    "origin retrieval failed before a complete response was retained",
                    coverage_state="failed",
                    actionable=True,
                ) from exc
            with response:
                status = int(response.getcode() or 0)
                if status in {301, 302, 303, 307, 308}:
                    if redirect_count >= self.max_redirects:
                        if allow_oa_fallback and _looks_like_paper_url(requested):
                            recovered = self._recover_open_access(
                                artifact,
                                requested=requested,
                                error_body=b"",
                            )
                            if recovered is not None:
                                return recovered
                        raise ArtifactFetchError(
                            "HOST_FETCH_REDIRECT_LIMIT",
                            "origin exceeded the redirect integrity limit",
                            coverage_state="failed",
                            actionable=True,
                        )
                    target = _http_redirect_target(response.headers, current)
                    if not target:
                        raise ArtifactFetchError(
                            "HOST_FETCH_REDIRECT_INVALID",
                            "origin redirect omitted a target",
                            coverage_state="failed",
                            actionable=True,
                        )
                    current = target
                    continue
                if status < 200 or status >= 300:
                    error_body = b""
                    if allow_oa_fallback and _looks_like_paper_url(requested):
                        try:
                            error_body = response.read(8192)
                        except Exception:
                            error_body = b""
                        recovered = self._recover_open_access(
                            artifact,
                            requested=requested,
                            error_body=error_body,
                        )
                        if recovered is not None:
                            return recovered
                    raise ArtifactFetchError(
                        f"HOST_FETCH_HTTP_{status or 'UNKNOWN'}",
                        f"origin returned HTTP {status or 'unknown'}",
                        coverage_state="inaccessible",
                        actionable=True,
                    )
                actual_url = _canonical_url(response.geturl())
                if actual_url != current:
                    raise ArtifactFetchError(
                        "HOST_FETCH_REDIRECT_UNOBSERVED",
                        "transport followed a redirect outside the guarded loop",
                        coverage_state="excluded",
                        actionable=False,
                    )
                peer = _peer_ip(response)
                if host not in self._allowed_test_hosts:
                    if (
                        peer is None
                        or not self._is_global(peer)
                        or self._normalise_ip(peer) not in resolved_addresses
                    ):
                        raise ArtifactFetchError(
                            "HOST_FETCH_PEER_UNVERIFIED",
                            "connected peer is absent, non-global or outside the guarded DNS answer",
                            coverage_state="excluded",
                            actionable=False,
                        )
                content_encoding = (response.headers.get("Content-Encoding") or "identity").casefold()
                if content_encoding not in {"", "identity"}:
                    raise ArtifactFetchError(
                        "HOST_FETCH_CONTENT_ENCODING_UNSUPPORTED",
                        "origin ignored identity encoding, so exact response bytes cannot be canonicalised",
                        coverage_state="inaccessible",
                        actionable=True,
                    )
                declared = response.headers.get("Content-Length")
                if declared and declared.isdecimal() and int(declared) > self.max_bytes:
                    raise ArtifactFetchError(
                        "HOST_FETCH_TOO_LARGE",
                        "origin declares more bytes than the integrity envelope",
                        coverage_state="inaccessible",
                        actionable=True,
                    )
                raw = response.read(self.max_bytes + 1)
                if len(raw) > self.max_bytes:
                    raise ArtifactFetchError(
                        "HOST_FETCH_TOO_LARGE",
                        "origin exceeds the integrity envelope",
                        coverage_state="inaccessible",
                        actionable=True,
                    )
                media_type = _media_type(response.headers.get("Content-Type"), raw)
                hop = _content_redirect_target(
                    headers=response.headers,
                    media_type=media_type,
                    raw=raw,
                    current=current,
                )
                if hop is not None:
                    if redirect_count >= self.max_redirects:
                        if allow_oa_fallback and _looks_like_paper_url(requested):
                            recovered = self._recover_open_access(
                                artifact,
                                requested=requested,
                                error_body=raw,
                            )
                            if recovered is not None:
                                return recovered
                        raise ArtifactFetchError(
                            "HOST_FETCH_REDIRECT_LIMIT",
                            "origin exceeded the redirect integrity limit",
                            coverage_state="failed",
                            actionable=True,
                        )
                    current = hop
                    continue
                retained = replace(
                    artifact,
                    url=requested,
                    final_url=actual_url,
                    media_type=media_type,
                    raw_bytes=raw,
                    payload_kind="host_http_response",
                    raw_http_response_verified=True,
                    # Host HTTP bytes are the binding. Recovery stubs start
                    # unverified so empty bytes cannot be sealed; a successful
                    # GET must flip this or retain() fails closed.
                    trace_verified=True,
                )
                if (
                    allow_oa_fallback
                    and _looks_like_paper_url(requested)
                    and not _is_retained_article(retained)
                ):
                    recovered = self._recover_open_access(
                        artifact,
                        requested=requested,
                        error_body=raw,
                    )
                    if recovered is not None:
                        return recovered
                return retained
        if allow_oa_fallback and _looks_like_paper_url(requested):
            recovered = self._recover_open_access(
                artifact,
                requested=requested,
                error_body=b"",
            )
            if recovered is not None:
                return recovered
        raise ArtifactFetchError(
            "HOST_FETCH_REDIRECT_LIMIT",
            "origin exceeded the redirect integrity limit",
            coverage_state="failed",
            actionable=True,
        )

    def _recover_open_access(
        self,
        artifact: ProviderArtifact,
        *,
        requested: str,
        error_body: bytes,
    ) -> ProviderArtifact | None:
        doi, pmcid, pmid = _paper_ids(requested, error_body)
        if doi is None and pmcid is None and pmid is None:
            pii = _elsevier_pii(requested, error_body)
            if pii:
                raw = self._fetch_lookup_bytes(
                    artifact, _europepmc_search_url(pii=pii)
                )
                record = _europepmc_first_result(raw) if raw else None
                if record is not None and _record_year_matches_pii(pii, record):
                    pmcid = _europepmc_pmcid(raw)
                    doi = _europepmc_doi(raw)
                if doi is None and pmcid is None:
                    pubmed = self._fetch_lookup_bytes(
                        artifact, _pubmed_pii_search_url(pii)
                    )
                    found_pmid = _pubmed_pmid(pubmed) if pubmed else None
                    if found_pmid:
                        epmc = self._fetch_lookup_bytes(
                            artifact, _europepmc_search_url(pmid=found_pmid)
                        )
                        record = _europepmc_first_result(epmc) if epmc else None
                        if record is not None and _record_year_matches_pii(
                            pii, record
                        ):
                            pmid = found_pmid
                            pmcid = _europepmc_pmcid(epmc) if epmc else None
                            doi = _europepmc_doi(epmc) if epmc else None
        if doi is None and pmcid is None and pmid is None:
            mdpi = _mdpi_parts(requested)
            if mdpi is not None:
                raw = self._fetch_lookup_bytes(
                    artifact, _europepmc_mdpi_search_url(*mdpi)
                )
                if raw is not None:
                    pmcid = _europepmc_pmcid(raw)
                    doi = _europepmc_doi(raw)
        if doi is None and pmcid is None and pmid is None:
            return None
        candidates: list[str] = []
        candidates.extend(_publisher_pdf_urls(requested, doi))
        if pmcid:
            candidates.extend(_europepmc_pdf_urls(pmcid))
        if doi:
            found = self._lookup_europepmc_pmcid(artifact, doi=doi)
            if found:
                candidates.extend(_europepmc_pdf_urls(found))
            candidates.extend(self._lookup_unpaywall_candidates(artifact, doi))
        if pmid and pmcid is None:
            found = self._lookup_europepmc_pmcid(artifact, pmid=pmid)
            if found:
                candidates.extend(_europepmc_pdf_urls(found))
        seen: set[str] = set()
        for url in candidates:
            if url in seen or _is_blocked_oa_host(url):
                continue
            seen.add(url)
            try:
                got = self._retrieve(
                    replace(artifact, url=url),
                    allow_oa_fallback=False,
                )
            except ArtifactFetchError:
                continue
            if _is_retained_article(got):
                return replace(got, url=requested, final_url=got.final_url or url)
        return None

    def _lookup_unpaywall_candidates(
        self, artifact: ProviderArtifact, doi: str
    ) -> list[str]:
        raw = self._fetch_lookup_bytes(artifact, _unpaywall_request_url(doi))
        if raw is None:
            return []
        return _unpaywall_candidates(raw)

    def _lookup_unpaywall_pdf(
        self, artifact: ProviderArtifact, doi: str
    ) -> str | None:
        urls = self._lookup_unpaywall_candidates(artifact, doi)
        return urls[0] if urls else None

    def _lookup_europepmc_pmcid(
        self,
        artifact: ProviderArtifact,
        *,
        doi: str | None = None,
        pmid: str | None = None,
        pii: str | None = None,
    ) -> str | None:
        raw = self._fetch_lookup_bytes(
            artifact, _europepmc_search_url(doi=doi, pmid=pmid, pii=pii)
        )
        if raw is None:
            return None
        return _europepmc_pmcid(raw)

    def _fetch_lookup_bytes(
        self, artifact: ProviderArtifact, url: str
    ) -> bytes | None:
        try:
            got = self._retrieve(
                replace(artifact, url=url),
                allow_oa_fallback=False,
            )
        except ArtifactFetchError:
            return None
        return got.raw_bytes

    def _validated_target(self, url: str) -> tuple[str, int, frozenset[str]]:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").casefold()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if host in self._allowed_test_hosts:
            return host, port, frozenset()
        try:
            addresses = set(self._resolver(host, port))
        except OSError as exc:
            raise ArtifactFetchError(
                "HOST_FETCH_DNS_FAILED",
                "origin hostname could not be resolved",
                coverage_state="failed",
                actionable=True,
            ) from exc
        normalized = frozenset(self._normalise_ip(address) for address in addresses)
        if not normalized or any(not self._is_global(address) for address in normalized):
            raise ArtifactFetchError(
                "HOST_FETCH_PRIVATE_DESTINATION",
                "origin resolves to a private, local or special-use address",
                coverage_state="excluded",
                actionable=False,
            )
        return host, port, normalized

    @staticmethod
    def _is_global(value: str) -> bool:
        try:
            return ipaddress.ip_address(value).is_global
        except ValueError:
            return False

    @staticmethod
    def _normalise_ip(value: str) -> str:
        try:
            return ipaddress.ip_address(value).compressed
        except ValueError:
            return value


__all__ = ["HostSourceFetcher"]
