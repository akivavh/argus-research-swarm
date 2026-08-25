from __future__ import annotations

import io
import urllib.error
import urllib.parse
from email.message import Message

import pytest

from research_swarm.host_fetch import HostSourceFetcher
from research_swarm.provider import ArtifactFetchError, ProviderArtifact


class Response:
    def __init__(
        self,
        *,
        url: str,
        body: bytes = b"",
        status: int = 200,
        content_type: str = "text/plain; charset=utf-8",
        location: str | None = None,
        refresh: str | None = None,
        peer_ip: str = "93.184.216.34",
    ) -> None:
        self._url = url
        self._body = io.BytesIO(body)
        self._status = status
        self.peer_ip = peer_ip
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(body))
        if location:
            self.headers["Location"] = location
        if refresh:
            self.headers["Refresh"] = refresh

    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def getcode(self) -> int:
        return self._status

    def geturl(self) -> str:
        return self._url

    def read(self, count: int = -1) -> bytes:
        return self._body.read(count)


def traced(url: str = "https://public.test/doc") -> ProviderArtifact:
    return ProviderArtifact(
        source_id="official",
        url=url,
        media_type="text/plain",
        raw_bytes=b"provider rendering",
        trace_verified=True,
        payload_kind="provider_extracted_text",
        raw_http_response_verified=False,
        tool_call_id="fetch-1",
        tool_result_sha256="1" * 64,
    )


def test_origin_bytes_replace_provider_rendering_and_preserve_trace_binding() -> None:
    fetcher = HostSourceFetcher(
        resolver=lambda *_: ["93.184.216.34"],
        opener=lambda request, _timeout: Response(
            url=request.full_url,
            body=b"exact origin bytes\n",
            content_type="text/plain; charset=utf-8",
        ),
    )
    artifact = fetcher(traced())
    assert artifact.raw_bytes == b"exact origin bytes\n"
    assert artifact.media_type == "text/plain; charset=utf-8"
    assert artifact.payload_kind == "host_http_response"
    assert artifact.raw_http_response_verified is True
    assert artifact.trace_verified is True
    assert artifact.tool_call_id == "fetch-1"
    assert artifact.tool_result_sha256 == "1" * 64


def test_recovery_stub_binds_after_successful_host_get(tmp_path) -> None:
    from research_swarm.retention import RetentionError, RetentionStore

    stub = ProviderArtifact(
        source_id="paper-1",
        url="https://public.test/paper",
        media_type="application/octet-stream",
        raw_bytes=b"",
        tool_name="HostSourceFetcher",
        trace_verified=False,
        payload_kind="host_http_response",
        raw_http_response_verified=False,
        tool_call_id=None,
    )
    store = RetentionStore(tmp_path)
    with pytest.raises(RetentionError) as unverified:
        store.retain(stub)
    assert unverified.value.code == "UNVERIFIED_PROVIDER_ARTIFACT"

    fetcher = HostSourceFetcher(
        resolver=lambda *_: ["93.184.216.34"],
        opener=lambda request, _timeout: Response(
            url=request.full_url,
            body=b"host recovered bytes\n",
            content_type="text/plain; charset=utf-8",
        ),
    )
    artifact = fetcher(stub)
    assert artifact.trace_verified is True
    assert artifact.raw_http_response_verified is True
    assert artifact.raw_bytes == b"host recovered bytes\n"
    retained = store.retain(artifact)
    assert retained.trace_verified is True
    assert retained.raw_http_response_verified is True


def test_private_dns_and_private_redirect_fail_closed() -> None:
    private = HostSourceFetcher(resolver=lambda *_: ["127.0.0.1"])
    with pytest.raises(ArtifactFetchError) as blocked:
        private(traced())
    assert blocked.value.code == "HOST_FETCH_PRIVATE_DESTINATION"
    assert blocked.value.coverage_state == "excluded"

    responses = iter(
        [
            Response(
                url="https://public.test/doc",
                status=302,
                location="http://127.0.0.1/secret",
            )
        ]
    )
    redirect = HostSourceFetcher(
        resolver=lambda host, _port: (
            ["93.184.216.34"] if host == "public.test" else ["127.0.0.1"]
        ),
        opener=lambda *_: next(responses),
    )
    with pytest.raises(ArtifactFetchError) as redirected:
        redirect(traced())
    assert redirected.value.code == "HOST_FETCH_PRIVATE_DESTINATION"


def test_unobserved_redirect_credentials_and_oversize_fail_closed() -> None:
    resolver = lambda *_: ["93.184.216.34"]
    unobserved = HostSourceFetcher(
        resolver=resolver,
        opener=lambda *_: Response(url="https://other.test/doc", body=b"x"),
    )
    with pytest.raises(ArtifactFetchError) as redirected:
        unobserved(traced())
    assert redirected.value.code == "HOST_FETCH_REDIRECT_UNOBSERVED"

    with pytest.raises(ArtifactFetchError) as credentials:
        HostSourceFetcher(resolver=resolver)(traced("https://user:pass@public.test/doc"))
    assert credentials.value.code == "HOST_FETCH_INVALID_URL"

    oversized = HostSourceFetcher(
        max_bytes=3,
        resolver=resolver,
        opener=lambda request, _timeout: Response(url=request.full_url, body=b"four"),
    )
    with pytest.raises(ArtifactFetchError) as too_large:
        oversized(traced())
    assert too_large.value.code == "HOST_FETCH_TOO_LARGE"


def test_cross_host_http_and_content_redirects_are_followed() -> None:
    public_ip = "93.184.216.34"

    def resolver(host: str, _port: int) -> list[str]:
        return [public_ip]

    hops = iter(
        [
            Response(
                url="https://nextflow.test/docs",
                status=302,
                location="https://seqera.test/docs",
            ),
            Response(
                url="https://seqera.test/docs",
                body=b"seqera origin\n",
                content_type="text/plain; charset=utf-8",
            ),
        ]
    )
    followed = HostSourceFetcher(resolver=resolver, opener=lambda *_: next(hops))(
        traced("https://nextflow.test/docs")
    )
    assert followed.raw_bytes == b"seqera origin\n"
    assert followed.url == "https://nextflow.test/docs"
    assert followed.final_url == "https://seqera.test/docs"

    refresh_hops = iter(
        [
            Response(
                url="https://nextflow.test/docs",
                body=b"<html>move</html>",
                content_type="text/html; charset=utf-8",
                refresh="0; url=https://seqera.test/docs",
            ),
            Response(
                url="https://seqera.test/docs",
                body=b"refresh origin\n",
                content_type="text/plain; charset=utf-8",
            ),
        ]
    )
    refreshed = HostSourceFetcher(
        resolver=resolver, opener=lambda *_: next(refresh_hops)
    )(traced("https://nextflow.test/docs"))
    assert refreshed.raw_bytes == b"refresh origin\n"
    assert refreshed.final_url == "https://seqera.test/docs"

    meta_hops = iter(
        [
            Response(
                url="https://nextflow.test/docs",
                body=(
                    b'<html><head><meta http-equiv="refresh" '
                    b'content="0; url=https://seqera.test/docs"></head></html>'
                ),
                content_type="text/html; charset=utf-8",
            ),
            Response(
                url="https://seqera.test/docs",
                body=b"meta origin\n",
                content_type="text/plain; charset=utf-8",
            ),
        ]
    )
    meta = HostSourceFetcher(resolver=resolver, opener=lambda *_: next(meta_hops))(
        traced("https://nextflow.test/docs")
    )
    assert meta.raw_bytes == b"meta origin\n"

    slow = HostSourceFetcher(
        resolver=resolver,
        opener=lambda request, _timeout: Response(
            url=request.full_url,
            body=b"<html>stay</html>",
            content_type="text/html; charset=utf-8",
            refresh="5; url=https://seqera.test/docs",
        ),
    )(traced("https://nextflow.test/docs"))
    assert slow.raw_bytes == b"<html>stay</html>"
    assert slow.final_url == "https://nextflow.test/docs"

    private_refresh = iter(
        [
            Response(
                url="https://public.test/doc",
                body=b"<html>bounce</html>",
                content_type="text/html; charset=utf-8",
                refresh="0; url=http://127.0.0.1/secret",
            )
        ]
    )
    blocked = HostSourceFetcher(
        resolver=lambda host, _port: (
            [public_ip] if host == "public.test" else ["127.0.0.1"]
        ),
        opener=lambda *_: next(private_refresh),
    )
    with pytest.raises(ArtifactFetchError) as captured:
        blocked(traced())
    assert captured.value.code == "HOST_FETCH_PRIVATE_DESTINATION"


def test_pdf_requires_real_pdf_bytes_not_provider_text() -> None:
    fake_pdf = HostSourceFetcher(
        resolver=lambda *_: ["93.184.216.34"],
        opener=lambda request, _timeout: Response(
            url=request.full_url,
            body=b"%PDF-1.7\nreal binary payload",
            content_type="application/pdf",
        ),
    )(traced("https://public.test/paper.pdf"))
    assert fake_pdf.media_type == "application/pdf"
    assert fake_pdf.raw_bytes.startswith(b"%PDF-")


def _public_resolver(host: str, _port: int) -> list[str]:
    if host in {"127.0.0.1", "localhost"}:
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def test_doi_403_recovers_unpaywall_pdf_and_keeps_requested_url() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "doi.org" in url:
            return Response(url=url, status=403, body=b"paywall")
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":'
                    b'"https://oa.test/paper.pdf"}}'
                ),
                content_type="application/json",
            )
        if "oa.test" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\noa-bytes",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://doi.org/10.1038/s41586-025-01234-5")
    )
    assert artifact.url == "https://doi.org/10.1038/s41586-025-01234-5"
    assert artifact.final_url == "https://oa.test/paper.pdf"
    assert artifact.raw_bytes == b"%PDF-1.7\noa-bytes"
    assert artifact.raw_http_response_verified is True


def test_pmc_403_recovers_europepmc_pdf() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "pmc.ncbi.nlm.nih.gov" in url:
            return Response(url=url, status=403, body=b"bot wall")
        if "europepmc.org/articles/PMC12175738" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nepmc",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://pmc.ncbi.nlm.nih.gov/articles/PMC12175738")
    )
    assert artifact.url == "https://pmc.ncbi.nlm.nih.gov/articles/PMC12175738"
    assert artifact.raw_bytes.startswith(b"%PDF-")
    assert "europepmc.org" in (artifact.final_url or "")


def test_europepmc_pmid_403_recovers_europepmc_pdf() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "europepmc.org/article/MED/38964369" in url:
            return Response(url=url, status=403, body=b"bot wall")
        if "europepmc/webservices/rest/search" in url and "38964369" in url:
            return Response(
                url=url,
                body=b'{"resultList":{"result":[{"pmcid":"PMC12175738"}]}}',
                content_type="application/json",
            )
        if "europepmc.org/articles/PMC12175738" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nepmc-pmid",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://europepmc.org/article/MED/38964369")
    )
    assert artifact.url == "https://europepmc.org/article/MED/38964369"
    assert artifact.raw_bytes.startswith(b"%PDF-")
    assert "europepmc.org" in (artifact.final_url or "")


def test_non_paper_403_stays_inaccessible() -> None:
    fetcher = HostSourceFetcher(
        resolver=_public_resolver,
        opener=lambda request, _timeout: Response(
            url=request.full_url, status=403, body=b"no"
        ),
    )
    with pytest.raises(ArtifactFetchError) as captured:
        fetcher(traced("https://public.test/doc"))
    assert captured.value.code == "HOST_FETCH_HTTP_403"
    assert captured.value.coverage_state == "inaccessible"


def test_unpaywall_scihub_pdf_is_not_followed() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "doi.org" in url:
            return Response(url=url, status=403, body=b"paywall")
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":'
                    b'"https://sci-hub.se/10.1038/s41586-025-01234-5"}}'
                ),
                content_type="application/json",
            )
        return Response(url=url, status=404, body=b"missing")

    with pytest.raises(ArtifactFetchError) as captured:
        HostSourceFetcher(resolver=_public_resolver, opener=opener)(
            traced("https://doi.org/10.1038/s41586-025-01234-5")
        )
    assert captured.value.code == "HOST_FETCH_HTTP_403"


def test_private_oa_pdf_falls_back_to_original_403() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "doi.org" in url:
            return Response(url=url, status=403, body=b"paywall")
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":'
                    b'"http://127.0.0.1/paper.pdf"}}'
                ),
                content_type="application/json",
            )
        return Response(url=url, status=404, body=b"missing")

    with pytest.raises(ArtifactFetchError) as captured:
        HostSourceFetcher(resolver=_public_resolver, opener=opener)(
            traced("https://doi.org/10.1038/s41586-025-01234-5")
        )
    assert captured.value.code == "HOST_FETCH_HTTP_403"


def test_publisher_403_html_citation_doi_recovers_unpaywall_pdf() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "gimjournal.org" in url:
            return Response(
                url=url,
                status=403,
                body=(
                    b'<meta name="citation_doi" '
                    b'content="10.1038/s41586-025-01234-5">'
                ),
                content_type="text/html",
            )
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":'
                    b'"https://oa.test/paper.pdf"}}'
                ),
                content_type="application/json",
            )
        if "oa.test" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\ncited",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\ncited"
    assert artifact.final_url == "https://oa.test/paper.pdf"


def test_europepmc_getpdf_is_tried_before_render() -> None:
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "pmc.ncbi.nlm.nih.gov" in url:
            return Response(url=url, status=403, body=b"bot wall")
        if "europepmc.org/api/getPdf" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\ngetpdf",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://pmc.ncbi.nlm.nih.gov/articles/PMC12175738")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\ngetpdf"
    assert artifact.final_url and "getPdf" in artifact.final_url
    epmc = [url for url in seen if "europepmc.org" in url]
    assert epmc[0].startswith("https://europepmc.org/api/getPdf")


def test_paper_transport_error_recovers_europepmc_getpdf() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "europepmc.org/api/getPdf" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\ngetpdf-transport",
                content_type="application/pdf",
            )
        if "europepmc.org/articles/PMC12318660" in url:
            raise urllib.error.URLError("timed out")
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://europepmc.org/articles/PMC12318660")
    )
    assert artifact.url == "https://europepmc.org/articles/PMC12318660"
    assert artifact.raw_bytes == b"%PDF-1.7\ngetpdf-transport"
    assert artifact.final_url and "getPdf" in artifact.final_url


def test_paper_200_html_cookie_wall_recovers_unpaywall_pdf() -> None:
    requested = (
        "https://www.nature.com/articles/"
        "10.1186/s13073-025-01546-1"
    )

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "www.nature.com" in url:
            return Response(
                url=url,
                body=b"<html>cookie wall</html>",
                content_type="text/html",
            )
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":'
                    b'"https://oa.test/paper.pdf"}}'
                ),
                content_type="application/json",
            )
        if "oa.test" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\ncookie-oa",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.url == requested
    assert artifact.raw_bytes == b"%PDF-1.7\ncookie-oa"
    assert artifact.final_url == "https://oa.test/paper.pdf"


def test_mdpi_and_gap_text_yield_paper_ids() -> None:
    from research_swarm.host_fetch import (
        _elsevier_pii,
        _looks_like_paper_url,
        _paper_ids,
        _seed_oa_url,
    )

    assert _looks_like_paper_url("https://www.mdpi.com/2073-4425/11/4/460")
    doi, pmcid, _pmid = _paper_ids(
        "https://www.nature.com/articles/10.1186/s13073-025-01546-1",
        b"Cross-host redirect; PMC PMC12539062 reCAPTCHA",
    )
    assert doi == "10.1186/s13073-025-01546-1"
    assert pmcid == "PMC12539062"
    assert (
        _seed_oa_url(
            "https://www.nature.com/articles/10.1186/s13073-025-01546-1",
            "Cross-host redirect; PMC PMC12539062 reCAPTCHA",
        )
        == "https://europepmc.org/articles/PMC12539062"
    )
    assert (
        _elsevier_pii(
            "https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext"
        )
        == "S1098-3600(25)00101-7"
    )
    nature_doi, nature_pmc, _ = _paper_ids(
        "https://www.nature.com/articles/s41586-025-10097-9",
        (
            b"<html><meta name='citation_doi' "
            b"content='10.1038/s41586-025-10097-9'>"
            b"cited 10.1038/nature17946 PMC4714940</html>"
        ),
    )
    assert nature_doi == "10.1038/s41586-025-10097-9"
    assert nature_pmc is None
    oup_doi, _, _ = _paper_ids(
        "https://academic.oup.com/bioinformatics/article/42/2/btaf623/8483023"
    )
    assert oup_doi == "10.1093/bioinformatics/btaf623"
    stolen_doi, stolen_pmc, _ = _paper_ids(
        "https://www.nature.com/articles/s41436-021-01203-z",
        (
            b"<html><meta name='citation_doi' "
            b"content='10.1038/nature17946'>"
            b"cited PMC4714940</html>"
        ),
    )
    assert stolen_doi == "10.1038/s41436-021-01203-z"
    assert stolen_pmc is None


def test_gim_pii_without_citation_doi_recovers_europepmc_getpdf() -> None:
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "gimjournal.org" in url:
            return Response(url=url, status=403, body=b"wall")
        if "europepmc/webservices/rest/search" in url:
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC12175738",'
                    b'"doi":"10.1038/s41586-025-01234-5"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\npii",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\npii"
    assert artifact.url == (
        "https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext"
    )
    assert any("S1098-3600" in url for url in seen)


def test_gim_pii_redirect_limit_recovers_europepmc_getpdf() -> None:
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "gimjournal.org" in url:
            hop = (
                "https://www.gimjournal.org/article/S1098-3600(25)00101-7/pdf"
                if url.endswith("/fulltext")
                else "https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext"
            )
            return Response(url=url, status=302, location=hop)
        if "europepmc/webservices/rest/search" in url:
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC12318660",'
                    b'"doi":"10.1038/s41586-025-01234-5",'
                    b'"pubYear":"2025"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nredirect-pii",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\nredirect-pii"
    assert any("europepmc.org/api/getPdf" in url for url in seen)


def test_citation_doi_beats_earlier_body_doi() -> None:
    from research_swarm.host_fetch import _paper_ids

    doi, _, _ = _paper_ids(
        "https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext",
        (
            b"see also 10.1038/nature17946 "
            b'<meta name="citation_doi" content="10.1038/s41586-025-01234-5">'
        ),
    )
    assert doi == "10.1038/s41586-025-01234-5"


def test_nature_cookie_wall_does_not_attach_cited_pmc() -> None:
    seen: list[str] = []
    requested = "https://www.nature.com/articles/s41586-025-10097-9"

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "nature.com/articles" in url:
            return Response(
                url=url,
                body=(
                    b"<html>cited 10.1038/nature17946 PMC4714940 "
                    b'<meta name="citation_doi" '
                    b'content="10.1038/s41586-025-10097-9"></html>'
                ),
                content_type="text/html",
            )
        if "api.unpaywall.org" in url:
            assert "s41586-025-10097-9" in url
            assert "nature17946" not in url
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"host_type":"publisher",'
                    b'"url_for_pdf":"https://www.nature.com/blocked.pdf"},'
                    b'"oa_locations":['
                    b'{"host_type":"publisher",'
                    b'"url_for_pdf":"https://www.nature.com/blocked.pdf"},'
                    b'{"host_type":"repository",'
                    b'"url_for_pdf":'
                    b'"https://www.ncbi.nlm.nih.gov/pmc/articles/'
                    b'PMC12999473/pdf/41586_2025_Article_10097.pdf"}'
                    b"]}"
                ),
                content_type="application/json",
            )
        if "nature.com/blocked.pdf" in url:
            return Response(url=url, status=403, body=b"bot")
        if "PMC12999473" in url or "41586_2025" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nnature-2025",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.raw_bytes == b"%PDF-1.7\nnature-2025"
    assert not any("PMC4714940" in url for url in seen)


def test_nature_2021_cookie_wall_uses_europepmc_doi_not_cited_landing() -> None:
    seen: list[str] = []
    requested = "https://www.nature.com/articles/s41436-021-01203-z"

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "nature.com/articles" in url:
            return Response(
                url=url,
                body=(
                    b"<html>cookie wall "
                    b'<meta name="citation_doi" '
                    b'content="10.1038/nature17946">'
                    b"PMC8776567</html>"
                ),
                content_type="text/html",
            )
        if "api.unpaywall.org" in url:
            assert "s41436-021-01203-z" in url
            assert "nature17946" not in url
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":null,'
                    b'"url":"https://www.ncbi.nlm.nih.gov/pmc/articles/8776567"},'
                    b'"oa_locations":['
                    b'{"host_type":"repository","url_for_pdf":null,'
                    b'"url":"https://www.ncbi.nlm.nih.gov/pmc/articles/8776567"},'
                    b'{"host_type":"repository","url_for_pdf":null,'
                    b'"url":"https://www.ncbi.nlm.nih.gov/pmc/articles/8488021"}'
                    b"]}"
                ),
                content_type="application/json",
            )
        if "europepmc/webservices/rest/search" in url:
            decoded = urllib.parse.unquote(url)
            assert "s41436-021-01203-z" in decoded
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC8488021",'
                    b'"doi":"10.1038/s41436-021-01203-z"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url and "PMC8488021" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nnature-2021",
                content_type="application/pdf",
            )
        if "europepmc.org/api/getPdf" in url and "PMC8776567" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\ncited-landing",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.raw_bytes == b"%PDF-1.7\nnature-2021"
    assert artifact.url == requested
    assert not any("nature17946" in url for url in seen)


def test_nature_publisher_pdf_used_when_europepmc_getpdf_500s() -> None:
    seen: list[str] = []
    requested = "https://www.nature.com/articles/s41436-021-01203-z"

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if url.rstrip("/").endswith(".pdf") and "nature.com/articles" in url:
            return Response(
                url=url,
                body=b"%PDF-1.4\nnature-2021-publisher",
                content_type="application/pdf",
            )
        if "nature.com/articles" in url:
            return Response(
                url=url,
                body=b"<html>cookie wall</html>",
                content_type="text/html",
            )
        if "europepmc.org/api/getPdf" in url:
            return Response(url=url, status=500, body=b"unavailable")
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.raw_bytes == b"%PDF-1.4\nnature-2021-publisher"
    assert artifact.url == requested
    assert any(url.endswith(".pdf") and "s41436-021-01203-z" in url for url in seen)


def test_unpaywall_ranks_pmc_pdf_ahead_of_publisher() -> None:
    from research_swarm.host_fetch import _unpaywall_pdf_urls, _unpaywall_pmcids

    raw = (
        b'{"best_oa_location":{"host_type":"publisher",'
        b'"url_for_pdf":"https://www.mdpi.com/pdf/genes.pdf"},'
        b'"oa_locations":['
        b'{"host_type":"publisher",'
        b'"url_for_pdf":"https://www.mdpi.com/pdf/genes.pdf"},'
        b'{"host_type":"repository","url_for_pdf":null,'
        b'"url":"https://www.ncbi.nlm.nih.gov/pmc/articles/7230372"}'
        b"]}"
    )
    assert _unpaywall_pdf_urls(raw) == ["https://www.mdpi.com/pdf/genes.pdf"]
    assert _unpaywall_pmcids(raw) == ["PMC7230372"]


def test_unpaywall_null_pdf_uses_pmc_landing_getpdf() -> None:
    requested = (
        "https://academic.oup.com/bioinformatics/article/42/2/btaf623/8483023"
    )

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "academic.oup.com" in url:
            return Response(url=url, status=403, body=b"bot wall")
        if "api.unpaywall.org" in url:
            assert "btaf623" in url
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"url_for_pdf":null,'
                    b'"url":"https://doi.org/10.1093/bioinformatics/btaf623"},'
                    b'"oa_locations":['
                    b'{"host_type":"repository","url_for_pdf":null,'
                    b'"url":"https://www.ncbi.nlm.nih.gov/pmc/articles/'
                    b'PMC12916173/"}'
                    b"]}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url and "PMC12916173" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\noup",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.raw_bytes == b"%PDF-1.7\noup"
    assert artifact.url == requested


def test_gim_pii_falls_back_to_pubmed_then_europepmc() -> None:
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "gimjournal.org" in url:
            return Response(url=url, status=403, body=b"wall")
        if "europepmc/webservices/rest/search" in url and "S1098-3600" in url:
            return Response(
                url=url,
                body=b'{"hitCount":0,"resultList":{"result":[]}}',
                content_type="application/json",
            )
        if "eutils.ncbi.nlm.nih.gov" in url:
            assert "[PII]" in urllib.parse.unquote(url)
            return Response(
                url=url,
                body=b'{"esearchresult":{"idlist":["40568962"]}}',
                content_type="application/json",
            )
        if "europepmc/webservices/rest/search" in url and "40568962" in url:
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC12318660",'
                    b'"doi":"10.1038/s41586-025-01234-5",'
                    b'"pubYear":"2025"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url and "PMC12318660" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\npubmed-pii",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\npubmed-pii"
    assert any("eutils.ncbi.nlm.nih.gov" in url for url in seen)


def test_gim_pii_year_mismatch_stays_403() -> None:
    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        if "gimjournal.org" in url:
            return Response(url=url, status=403, body=b"wall")
        if "europepmc/webservices/rest/search" in url and "S1098-3600" in url:
            return Response(
                url=url,
                body=b'{"hitCount":0,"resultList":{"result":[]}}',
                content_type="application/json",
            )
        if "eutils.ncbi.nlm.nih.gov" in url:
            return Response(
                url=url,
                body=b'{"esearchresult":{"idlist":["25741868"]}}',
                content_type="application/json",
            )
        if "europepmc/webservices/rest/search" in url and "25741868" in url:
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC4544753",'
                    b'"doi":"10.1038/s41586-015-0030-1",'
                    b'"pubYear":"2015"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        return Response(url=url, status=404, body=b"missing")

    with pytest.raises(ArtifactFetchError) as captured:
        HostSourceFetcher(resolver=_public_resolver, opener=opener)(
            traced("https://www.gimjournal.org/article/S1098-3600(21)03031-8/pdf")
        )
    assert captured.value.code == "HOST_FETCH_HTTP_403"


def test_mdpi_issn_search_recovers_europepmc_getpdf() -> None:
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "mdpi.com" in url:
            return Response(url=url, status=403, body=b"wall")
        if "europepmc/webservices/rest/search" in url:
            decoded = urllib.parse.unquote(url)
            if "2073-4425" not in decoded and "genes11040460" not in decoded:
                return Response(url=url, status=404, body=b"missing")
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC7230372",'
                    b'"doi":"10.3390/genes11040460"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "europepmc.org/api/getPdf" in url and "PMC7230372" in url:
            return Response(
                url=url,
                body=b"%PDF-1.7\nmdpi",
                content_type="application/pdf",
            )
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced("https://www.mdpi.com/2073-4425/11/4/460")
    )
    assert artifact.raw_bytes == b"%PDF-1.7\nmdpi"
    assert any("2073-4425" in url for url in seen)
    assert any("PAGE%3A460" in url or "PAGE:460" in urllib.parse.unquote(url) for url in seen)


def test_unpaywall_publisher_403_falls_back_to_europepmc_fulltextxml() -> None:
    requested = (
        "https://academic.oup.com/nargab/article-pdf/6/2/lqae031/56987776/lqae031.pdf"
    )
    xml = (
        b'<?xml version="1.0"?><article><body>NARGAB lqae031 full text</body></article>'
    )
    seen: list[str] = []

    def opener(request: object, _timeout: float) -> Response:
        url = request.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if "academic.oup.com" in url:
            return Response(url=url, status=403, body=b"bot wall")
        if "api.unpaywall.org" in url:
            return Response(
                url=url,
                body=(
                    b'{"best_oa_location":{"host_type":"publisher",'
                    b'"url_for_pdf":"' + requested.encode() + b'"},'
                    b'"oa_locations":[{"host_type":"publisher",'
                    b'"url_for_pdf":"' + requested.encode() + b'"}]}'
                ),
                content_type="application/json",
            )
        if "europepmc/webservices/rest/search" in url:
            assert "nargab" in urllib.parse.unquote(url).casefold()
            return Response(
                url=url,
                body=(
                    b'{"resultList":{"result":[{'
                    b'"pmcid":"PMC11044436",'
                    b'"doi":"10.1093/nargab/lqae031",'
                    b'"isOpenAccess":"Y"'
                    b"}]}}"
                ),
                content_type="application/json",
            )
        if "fullTextXML" in url and "PMC11044436" in url:
            return Response(
                url=url,
                body=xml,
                content_type="application/xml",
            )
        if "europepmc.org/api/getPdf" in url:
            return Response(url=url, status=404, body=b"missing")
        return Response(url=url, status=404, body=b"missing")

    artifact = HostSourceFetcher(resolver=_public_resolver, opener=opener)(
        traced(requested)
    )
    assert artifact.raw_bytes == xml
    assert artifact.url == requested
    assert artifact.final_url and "fullTextXML" in artifact.final_url
    assert any("europepmc/webservices/rest/search" in url for url in seen)
    assert any("fullTextXML" in url for url in seen)

