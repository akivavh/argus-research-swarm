"""Absences must arrive with the material they were measured against.

Regression case captured from live run ``rs_01M0AWV68EYYRBEPTQQ51T0T0Z`` on
2026-08-18. Its ledger stated every absence bounded to the documents actually
opened; its prose summary dropped the bound and reported a documentation gap
that did not exist. The fixture is that run's own ledger.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.contracts.policy import (
    bounded_absence_claims,
    publisher_domain,
    unresolved_claim_search_breadth,
)
from research_swarm.service import ResearchService

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "x1-bounded-absence-regression.v1.json"
)


@pytest.fixture(scope="module")
def ledger() -> dict[str, Any]:
    if not FIXTURE.is_file():
        pytest.skip("bounded-absence fixture is not in the public tree")
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_every_absence_names_the_sources_it_was_measured_against(
    ledger: dict[str, Any],
) -> None:
    rows = bounded_absence_claims(
        claims=ledger["claims"],
        evidence=ledger["evidence"],
        sources=ledger["sources"],
    )
    assert sorted(row["claim_id"] for row in rows) == ledger[
        "expected_bounded_absence_claim_ids"
    ]
    assert rows, "the captured run stated absences; the projection must show them"
    for row in rows:
        assert row["claim_text"]
        assert row["checked_sources"], row["claim_id"]
        assert all(source["url"] for source in row["checked_sources"])

    # The absence the prose widened rests on exactly one document. Seeing that
    # is the entire point: one page cannot establish that nobody documented it.
    render = next(
        row for row in rows if "causes it to render" in str(row["claim_text"])
    )
    assert [source["url"] for source in render["checked_sources"]] == [
        "https://docs.x.ai/build/keyboard-shortcuts"
    ]


def test_no_ledger_claim_ever_said_pasting_was_undocumented(
    ledger: dict[str, Any],
) -> None:
    """The prose invented a second absence the structured record never made."""

    texts = [str(claim["text"]) for claim in ledger["claims"]]
    assert any("causes it to render" in text for text in texts)
    assert not any(
        "does not document how to paste" in text.casefold() for text in texts
    )


def test_supported_findings_are_not_reported_as_absences(
    ledger: dict[str, Any],
) -> None:
    rows = bounded_absence_claims(
        claims=ledger["claims"],
        evidence=ledger["evidence"],
        sources=ledger["sources"],
    )
    absent = {row["claim_id"] for row in rows}
    supported = {
        str(packet["claim_id"])
        for packet in ledger["evidence"]
        if packet["evidence_relation"] == "supports"
        and packet["disposition"] == "adopt"
    }
    assert supported
    assert not (supported & absent)


def test_world_claim_settled_against_one_publisher_is_challenged(
    ledger: dict[str, Any],
) -> None:
    rows = unresolved_claim_search_breadth(
        claims=ledger["claims"],
        evidence=ledger["evidence"],
        sources=ledger["sources"],
    )
    assert sorted(row["claim_id"] for row in rows) == ledger[
        "expected_thin_search_claim_ids"
    ]
    assert rows
    assert all(row["authority_domains"] == ["x.ai"] for row in rows)


def test_claims_about_a_post_are_never_challenged_for_breadth(
    ledger: dict[str, Any],
) -> None:
    """Social is the correct authority for what a post says."""

    rows = unresolved_claim_search_breadth(
        claims=ledger["claims"],
        evidence=ledger["evidence"],
        sources=ledger["sources"],
    )
    post_claims = {
        str(packet["claim_id"])
        for packet in ledger["evidence"]
        if packet["scope"] == "about_the_post"
    }
    assert post_claims
    assert not (post_claims & {row["claim_id"] for row in rows})


def test_reading_a_second_publisher_clears_the_challenge(
    ledger: dict[str, Any],
) -> None:
    challenged = ledger["expected_thin_search_claim_ids"][0]
    sources = [*ledger["sources"], {
        "source_id": "source:repo",
        "url": (
            "https://raw.githubusercontent.com/xai-org/grok-build/main/crates/"
            "codegen/xai-grok-pager/docs/user-guide/03-keyboard-shortcuts.md"
        ),
        "kind": "material",
        "authority": "primary_repository",
        "scope": "about_the_world",
        "access_state": "retrieved",
    }]
    evidence = [*ledger["evidence"], {
        "evidence_id": "evidence:repo",
        "claim_id": challenged,
        "source_id": "source:repo",
        "evidence_relation": "insufficient",
        "scope": "about_the_world",
        "disposition": "followup_required",
    }]
    rows = unresolved_claim_search_breadth(
        claims=ledger["claims"], evidence=evidence, sources=sources
    )
    assert challenged not in {row["claim_id"] for row in rows}


def test_report_section_prints_each_absence_with_its_sources(
    ledger: dict[str, Any],
) -> None:
    section = ResearchService._absence_section(
        {
            "absence_ledger": bounded_absence_claims(
                claims=ledger["claims"],
                evidence=ledger["evidence"],
                sources=ledger["sources"],
            ),
            "search_breadth_challenges": unresolved_claim_search_breadth(
                claims=ledger["claims"],
                evidence=ledger["evidence"],
                sources=ledger["sources"],
            ),
        }
    )
    assert "What was looked at, and only that" in section
    assert "https://docs.x.ai/build/keyboard-shortcuts" in section
    assert "publishers read: x.ai" in section
    assert ResearchService._absence_section({}) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://docs.x.ai/build/overview", "x.ai"),
        ("https://x.ai/build/changelog", "x.ai"),
        ("https://raw.githubusercontent.com/xai-org/grok-build/main/a.md", "githubusercontent.com"),
        ("not a url", None),
        (None, None),
    ],
)
def test_publisher_domain_groups_a_vendor_subdomains_together(
    url: str | None, expected: str | None
) -> None:
    assert publisher_domain(url) == expected


def test_ground_truth_stays_pinned_to_what_was_verified(
    ledger: dict[str, Any],
) -> None:
    """The answer the run missed, with the bytes that prove it exists."""

    truth = ledger["ground_truth"]
    assert truth["answer"] == "yes"
    assert truth["url"].startswith("https://raw.githubusercontent.com/xai-org/grok-build/")
    assert "Alt+V" in truth["verbatim"]


def test_controller_publishes_the_absence_ledger_and_challenge_event() -> None:
    """The projection has to reach a real run, not just the pure function."""

    from tests.test_dynamic_controller import claim, output, request, source

    from research_swarm.controller import ResearchController
    from research_swarm.provider import ScriptedProvider

    url = "https://docs.vendor.test/manual"
    only_page = source(
        "manual",
        url,
        kind="material",
        authority="primary_publisher",
        scope="about_the_world",
        access_state="retrieved",
    )
    silent = claim(
        "silent",
        "manual",
        "The vendor manual retrieved for this run does not mention the feature.",
        None,
        relation="not_observed",
    )
    events: list[tuple[str, dict[str, Any]]] = []
    result = ResearchController(
        ScriptedProvider([output(sources=[only_page], claims=[silent])]),
        event_sink=lambda name, value: events.append((name, dict(value))),
    ).execute(request(), "run-bounded-absence")

    assert result.state == "COMPLETED"
    assert [row["claim_text"] for row in result.absence_ledger] == [silent["text"]]
    assert [
        source["url"]
        for source in result.absence_ledger[0]["checked_sources"]
    ] == [url]
    # No retention store ran, so the host never kept the page's bytes and
    # downgrades it to a proposed lead. Nothing was read, which is the
    # strongest form of the same challenge rather than an exception to it.
    assert [row["authority_domains"] for row in result.search_breadth_challenges] == [[]]
    assert any(name == "search_breadth_challenged" for name, _ in events)

    # The projection survives a checkpoint round trip like any other ledger part.
    restored = type(result).from_checkpoint(result.to_dict())
    assert restored.absence_ledger == result.absence_ledger
    assert restored.search_breadth_challenges == result.search_breadth_challenges
