"""Issue #234: the report header counts claims retrieved from a primary page."""

from __future__ import annotations

from research_swarm.research_record import render_report


def _record() -> dict[str, object]:
    return {
        "state": "COMPLETED",
        "request": {"owner_context": []},
        "synthesis": {
            "confidence": 0.5,
            "stop_reason": "The panel finished the deliverable.",
            "recommendation": {
                "decision": "HOLD",
                "summary": "The written term is the one the opened page states.",
            },
        },
        "claims": [
            {
                "claim_id": "from-page",
                "text": "The opened terms page states the withdrawal form.",
            },
            {
                "claim_id": "from-lead",
                "text": "A search snippet mentions a different channel.",
            },
            {
                "claim_id": "also-from-page",
                "text": "The same opened page states the notice period.",
            },
        ],
        "sources": [
            {
                "source_id": "page",
                "kind": "material",
                "access_state": "retrieved",
                "url": "https://example.test/terms",
            },
            {
                "source_id": "lead",
                "kind": "lead",
                "access_state": "proposed",
                "url": "https://example.test/search",
            },
        ],
        "evidence": [
            {"claim_id": "from-page", "source_id": "page", "retrieved": True},
            {"claim_id": "from-page", "source_id": "page", "retrieved": True},
            {"claim_id": "also-from-page", "source_id": "page", "retrieved": True},
            {"claim_id": "from-lead", "source_id": "lead", "retrieved": False},
        ],
        "absence_ledger": [],
        "followups": [],
    }


def test_confidence_line_counts_primary_page_claims_once() -> None:
    report = render_report(_record())

    assert "Confidence: 0.500 · Primary-page claims: 2\n" in report
