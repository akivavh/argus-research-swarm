"""Brief rows carry bound sources, and Not verified omits adopted claims."""

from __future__ import annotations

from research_swarm.research_record import render_brief


def _record() -> dict:
    return {
        "claims": [
            {
                "claim_id": "c-open",
                "text": "The open point has no direct quote.",
            },
            {
                "claim_id": "c-adopted",
                "text": "The official page requires a pin.",
            },
            {
                "claim_id": "c-rejected",
                "text": "The old note is not the requirement.",
            },
        ],
        "sources": [
            {
                "source_id": "s-open",
                "url": "https://docs.example/open",
                "observed_at": "2026-10-01",
            },
            {
                "source_id": "s-adopted",
                "url": "https://docs.example/pin",
                "observed_at": "2026-10-03",
            },
            {
                "source_id": "s-rejected",
                "url": "https://docs.example/old",
                "observed_at": "2026-09-01",
            },
        ],
        "evidence": [
            {"claim_id": "c-open", "source_id": "s-open"},
            {"claim_id": "c-adopted", "source_id": "s-adopted"},
            {"claim_id": "c-rejected", "source_id": "s-rejected"},
        ],
        "epistemic": {
            "c-open": "followup_required",
            "c-adopted": "adopt",
            "c-rejected": "reject",
        },
    }


def test_bound_sources_fill_the_row_and_not_verified_skips_adopted() -> None:
    brief = render_brief(_record(), language="en")
    rows = [
        line
        for line in brief.splitlines()
        if line.startswith("|") and not line.startswith("| Figura") and not line.startswith("|---")
    ]
    assert rows[0].startswith("| The official page requires a pin. |")
    assert "https://docs.example/pin" in rows[0]
    assert "2026-10-03" in rows[0]
    assert "https://docs.example/open" in rows[1]
    assert "2026-10-01" in rows[1]
    assert "1 adopted, 1 rejected, 1 follow-up required." in brief
    not_verified = brief.split("## Not verified", 1)[1]
    assert "The official page requires a pin." not in not_verified
    assert "### Follow-up required" in not_verified
    assert "The open point has no direct quote." in not_verified
    assert "### Rejected" in not_verified
    assert "The old note is not the requirement." in not_verified
