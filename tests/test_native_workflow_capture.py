from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest

from research_swarm.native_workflow import project_deep_research_candidates
from research_swarm.native_workflow_capture import capture_native_citations
from research_swarm.provider import ArtifactFetchError, ProviderError
from research_swarm.retention import RetentionStore


def projection():
    packet = json.loads((Path(__file__).parent / "fixtures/issue173_native_workflow.json").read_text())
    return project_deep_research_candidates(**{key: packet[key] for key in (
        "parent_session_id", "workflow_id", "script_sha256", "observed_at",
        "state", "journal", "session_documents",
    )})


def test_report_only_urls_are_captured_and_failures_preserved_without_native_tool_receipts(tmp_path):
    original = projection()
    before = deepcopy(original.provenance)
    report = "See [report-only](https://example.org/only_(new)#section), <https://example.org/unavailable>."
    requested = []

    def fetch(artifact):
        requested.append(artifact.url)
        assert artifact.tool_name == "HostFetch"
        assert artifact.tool_call_id is artifact.tool_result_sha256 is None
        if artifact.url.endswith("unavailable"):
            raise ArtifactFetchError("HOST_FETCH_HTTP_ERROR", "HTTP 404", coverage_state="inaccessible", actionable=True)
        return replace(artifact, raw_bytes=b"Captured publisher text.\n", media_type="text/plain",
                       final_url=artifact.url, payload_kind="raw_http_response", raw_http_response_verified=True)

    captured = capture_native_citations(original, report, fetcher=fetch, observed_at="2026-11-06T00:00:00Z")
    assert "https://example.org/only_(new)" in requested
    assert "https://example.org/unavailable" in requested
    assert len(requested) == len(set(requested))
    dispositions = {row["url"]: row for row in captured.url_dispositions}
    assert set(dispositions) == set(requested)
    assert dispositions["https://example.org/unavailable"]["state"] == "inaccessible"
    assert "404" in dispositions["https://example.org/unavailable"]["cause"]
    assert all(a.tool_name == "HostFetch" for a in captured.artifacts)
    for artifact in captured.artifacts:
        retained = RetentionStore(tmp_path).retain(artifact)
        assert RetentionStore(tmp_path).verify(retained)
        assert dispositions[artifact.url]["raw_sha256"] == hashlib.sha256(artifact.raw_bytes).hexdigest()
    assert not captured.output.verification_results
    assert all(c["relation"] == "insufficient" and c["quote"] is None for c in captured.output.claims)
    assert all(s["kind"] == "lead" and s["authority"] == "none" for s in captured.output.sources)
    assert original.provenance == before


def test_unverified_fetch_bytes_cannot_receive_a_retained_disposition():
    with pytest.raises(ProviderError, match="origin"):
        capture_native_citations(projection(), "", fetcher=lambda artifact: replace(artifact, raw_bytes=b"prose"),
                                 observed_at="2026-11-06T00:00:00Z")


def test_citation_inventory_preserves_markdown_html_and_bare_url_identity():
    report = (
        "[balanced](https://example.org/a_(b)#part) "
        "<a href='https://example.org/html?a=1&amp;b=2'>source</a> "
        "Bare https://example.org/plain. "
        "[again](https://example.org/a_(b)#other)"
    )
    def fetch(artifact):
        return replace(artifact, raw_bytes=b"Origin text", media_type="text/plain",
                       raw_http_response_verified=True)
    captured = capture_native_citations(projection(), report, fetcher=fetch, observed_at="2026-11-06T00:00:00Z")
    rows = {row["url"]: row for row in captured.url_dispositions}
    assert "https://example.org/html?a=1&b=2" in rows
    assert "https://example.org/plain" in rows
    assert len(rows["https://example.org/a_(b)"]["occurrences"]) == 2


def test_non_http_citations_are_explicit_gaps_and_never_trigger_local_file_reads():
    def fetch(artifact):
        return replace(artifact, raw_bytes=b"Origin text", media_type="text/plain", raw_http_response_verified=True)
    captured = capture_native_citations(projection(),
        "[local](file:///private/untrusted.md) [relative](docs/unprovided.md)",
        fetcher=fetch, observed_at="2026-11-06T00:00:00Z")
    rows = {row["locator"]: row for row in captured.non_http_dispositions}
    assert set(rows) == {"file:///private/untrusted.md", "docs/unprovided.md"}
    assert all(row["state"] == "inaccessible" and row["cause"] for row in rows.values())
