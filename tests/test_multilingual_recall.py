"""Issue #10: AUTO collects related URLs across languages; it does not rank.

Design is bound to run rs_01M13F6T1W3AD5JJ3YSGVY1V9Q. Tests pin the host
mechanisms that follow those claims, not a live web search.
"""

from __future__ import annotations

import json
import uuid

import pytest

from research_swarm.multilingual_recall import (
    AUTO_COLLECTION_OVERLAY_LINES,
    allocate_followup_budget,
    count_distinct_urls,
    guess_query_language,
    plan_language_probes,
    source_language_fields,
)
from research_swarm.provider import (
    ProviderError,
    ProviderInvocation,
    WorkerOutput,
    _build_prompt,
)


def test_spanish_question_is_not_word_translated_into_probe_queries() -> None:
    question = (
        "qué dice la normativa de protección de datos en Alemania "
        "sobre el consentimiento"
    )
    probes = plan_language_probes(question)
    languages = [probe.language for probe in probes]
    assert "es" in languages
    assert "en" in languages
    assert "de" in languages
    assert all(probe.query_text == question for probe in probes)
    assert all(probe.dictionary_translated is False for probe in probes)


def test_english_question_names_french_without_inventing_a_world_language_list() -> None:
    probes = plan_language_probes("What do French sources say about NeuCLIR recall?")
    languages = {probe.language for probe in probes}
    assert languages == {"en", "fr"}
    assert all(probe.dictionary_translated is False for probe in probes)


def test_literal_keyword_dump_is_not_a_probe_strategy() -> None:
    probes = plan_language_probes("protección de datos consentimiento")
    joined = " ".join(probe.query_text for probe in probes)
    assert "data protection consent" not in joined
    assert "Datenschutz" not in joined


def test_yield_counts_distinct_urls_not_domains_or_ndcg() -> None:
    urls = [
        "https://example.org/a",
        "https://example.org/b",
        "https://example.org/a#frag",
        "https://other.test/a",
    ]
    assert count_distinct_urls(urls) == 3


def test_zero_yield_language_is_kept_and_not_treated_as_empty_collection() -> None:
    allocation = allocate_followup_budget(
        {"es": 4, "en": 0, "de": 2},
        extra_slots=3,
    )
    assert set(allocation) == {"es", "en", "de"}
    assert allocation["en"].zero_hits_means == "not_absence"
    assert allocation["en"].followup_slots == 0
    assert allocation["es"].followup_slots + allocation["de"].followup_slots == 3
    assert allocation["es"].followup_slots > allocation["de"].followup_slots


def test_all_zero_yield_does_not_drop_languages() -> None:
    allocation = allocate_followup_budget({"es": 0, "en": 0}, extra_slots=2)
    assert set(allocation) == {"es", "en"}
    assert all(item.zero_hits_means == "not_absence" for item in allocation.values())
    assert sum(item.followup_slots for item in allocation.values()) == 2


def test_source_language_fields_separate_query_restrict_and_content() -> None:
    fields = source_language_fields(
        query_language="es",
        language_restrict="lang_de",
        content_language="de",
        http_content_language="de, en",
    )
    assert fields["query_language"] == "es"
    assert fields["language_restrict"] == "lang_de"
    assert fields["content_language"] == "de"
    assert "http_content_language" not in fields


def test_auto_prompt_is_a_collector_not_a_ranker() -> None:
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-auto-collect",
            attempt_id="attempt:auto-collect",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:principal",
                "capability": "DISCOVERY",
                "objective": "Collect related URLs.",
            },
            request={
                "question": "qué evidencia hay en alemán sobre recall CLIR",
                "deliverable": "Related URLs.",
                "mode": "AUTO",
                "local_sources": [],
            },
        )
    )
    for line in AUTO_COLLECTION_OVERLAY_LINES:
        assert line in prompt
    payload = json.loads(prompt.split("\n\n", 1)[1])
    probes = payload["language_probes"]
    assert {row["language"] for row in probes} >= {"es", "en", "de"}
    assert all(row["dictionary_translated"] is False for row in probes)
    assert all(row["query_text"] == payload["request"]["question"] for row in probes)


def test_panel_prompt_does_not_get_auto_collection_overlay() -> None:
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-panel",
            attempt_id="attempt:panel",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:roster:m1",
                "capability": "DOMAIN_ADJUDICATION",
                "objective": "Adjudicate mechanisms.",
            },
            request={
                "question": "qué evidencia hay en alemán sobre recall CLIR",
                "deliverable": "Adjudication.",
                "mode": "PANEL",
                "local_sources": [],
            },
        )
    )
    assert AUTO_COLLECTION_OVERLAY_LINES[0] not in prompt
    payload = json.loads(prompt.split("\n\n", 1)[1])
    assert "language_probes" not in payload


def test_worker_source_may_carry_language_provenance() -> None:
    payload = {
        "summary": "collected",
        "sources": [
            {
                "source_id": "s1",
                "parent_source_id": None,
                "kind": "lead",
                "url": "https://example.org/paper",
                "title": "paper",
                "publisher": "example",
                "authority": "none",
                "scope": "about_source_content",
                "observed_at": "2026-08-28T00:00:00Z",
                "access_state": "proposed",
                "exact_gap": "Lead only.",
                "query_language": "es",
                "language_restrict": None,
                "content_language": "de",
            }
        ],
        "claims": [],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "Collected related URLs.",
    }
    parsed = WorkerOutput.from_mapping(payload)
    assert parsed.sources[0]["query_language"] == "es"
    assert parsed.sources[0]["content_language"] == "de"


def test_worker_source_rejects_http_content_language_as_written_language() -> None:
    payload = {
        "summary": "collected",
        "sources": [
            {
                "source_id": "s1",
                "parent_source_id": None,
                "kind": "lead",
                "url": "https://example.org/paper",
                "title": "paper",
                "publisher": "example",
                "authority": "none",
                "scope": "about_source_content",
                "observed_at": "2026-08-28T00:00:00Z",
                "access_state": "proposed",
                "exact_gap": "Lead only.",
                "http_content_language": "de",
            }
        ],
        "claims": [],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "Collected related URLs.",
    }
    with pytest.raises(ProviderError) as captured:
        WorkerOutput.from_mapping(payload)
    assert captured.value.code == "WORKER_SCHEMA_INVALID"


def test_guess_query_language_uses_function_words_not_a_cld3_claim() -> None:
    assert guess_query_language("qué dice la ley sobre el consentimiento") == "es"
    assert guess_query_language("what does the statute say about consent") == "en"
