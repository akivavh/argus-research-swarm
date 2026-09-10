"""Issue #125: proposition identity at merge, linked before synthesis."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from research_swarm.research_record import build_research_record
from research_swarm.service import ResearchService
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from tests.test_client_selected_controller import _execute_two_member_panel
from tests.test_dynamic_controller import artifact, claim, output, source
from tests.test_research_record import _result


PROPOSITION_TEXT = "The rotation removes Ancient Box."
SUPPORT_QUOTE = "The rotation removes Ancient Box from the active pool."
REJECT_QUOTE = "The confirmatory check keeps Ancient Box in the active pool."


def _envelope(
    *,
    source_id: str,
    url: str,
    quote: str,
    text: str,
    relation: str,
    scope: str,
    kind: str = "material",
) -> dict[str, Any]:
    return {
        "output": output(
            sources=[
                source(
                    source_id,
                    url,
                    kind=kind,
                    authority="primary_publisher",
                    scope=scope,
                    access_state="retrieved",
                )
            ],
            claims=[claim("finding", source_id, text, quote, relation=relation)],
        ),
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def _two_lens_result(
    tmp_path: Path,
    *,
    suffix: str,
    librarian: dict[str, Any],
    red_team: dict[str, Any],
):
    return _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
        script={
            "branch:roster:librarian": [librarian],
            "branch:roster:red-team": [red_team],
        },
    )[0]


def test_same_text_opposed_dispositions_is_one_contested_proposition(
    tmp_path: Path,
) -> None:
    result = _two_lens_result(
        tmp_path,
        suffix="125-contested",
        librarian=_envelope(
            source_id="support-doc",
            url="https://official.example.test/support",
            quote=SUPPORT_QUOTE,
            text=PROPOSITION_TEXT,
            relation="supports",
            scope="about_the_world",
        ),
        red_team=_envelope(
            source_id="limit-doc",
            url="https://official.example.test/limit",
            quote=REJECT_QUOTE,
            text=PROPOSITION_TEXT,
            relation="contradicts",
            scope="about_the_world",
            kind="contradictory",
        ),
    )

    assert result.state == "COMPLETED"
    assert len(result.claims) == 2
    assert len({row["claim_id"] for row in result.claims}) == 2
    proposition_ids = {row["proposition_id"] for row in result.claims}
    assert len(proposition_ids) == 1
    dispositions = {
        row["claim_id"]: next(
            (
                event["disposition"]
                for event in reversed(result.ledger_revisions)
                if event["claim_id"] == row["claim_id"]
            ),
            None,
        )
        for row in result.claims
    }
    assert set(dispositions.values()) == {"adopt", "reject"}

    packets = result.evidence
    assert {row["evidence_relation"] for row in packets} >= {"supports", "contradicts"}
    support = next(row for row in packets if row["evidence_relation"] == "supports")
    contradict = next(row for row in packets if row["evidence_relation"] == "contradicts")
    assert contradict["source_id"] in support["counterevidence_source_ids"]
    assert support["source_id"] in contradict["counterevidence_source_ids"]

    record = build_research_record(
        result.to_dict(),
        state=result.state,
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    metrics = record["propositions"]
    assert metrics["normalization"] == "exact-text-scope.v1"
    assert metrics["observations"] == 2
    assert metrics["unique_propositions"] == 1
    assert metrics["contested_propositions"] == 1


def test_different_evidence_scope_splits_into_two_propositions(tmp_path: Path) -> None:
    result = _two_lens_result(
        tmp_path,
        suffix="125-scope",
        librarian=_envelope(
            source_id="world-doc",
            url="https://official.example.test/world",
            quote=SUPPORT_QUOTE,
            text=PROPOSITION_TEXT,
            relation="supports",
            scope="about_the_world",
        ),
        red_team=_envelope(
            source_id="source-doc",
            url="https://official.example.test/source-page",
            quote="The source page restates that the rotation removes Ancient Box.",
            text=PROPOSITION_TEXT,
            relation="supports",
            scope="about_source_content",
        ),
    )

    assert result.state == "COMPLETED"
    assert len(result.claims) == 2
    assert len({row["claim_id"] for row in result.claims}) == 2
    assert len({row["proposition_id"] for row in result.claims}) == 2
    for packet in result.evidence:
        assert packet.get("counterevidence_source_ids") in ([], None)

    record = build_research_record(
        result.to_dict(),
        state=result.state,
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    metrics = record["propositions"]
    assert metrics["observations"] == 2
    assert metrics["unique_propositions"] == 2
    assert metrics["contested_propositions"] == 0


def test_punctuation_does_not_merge_and_casefold_does(tmp_path: Path) -> None:
    dotted = _two_lens_result(
        tmp_path,
        suffix="125-punct",
        librarian=_envelope(
            source_id="doc-a",
            url="https://official.example.test/a",
            quote=SUPPORT_QUOTE,
            text="Ancient Box.",
            relation="supports",
            scope="about_the_world",
        ),
        red_team=_envelope(
            source_id="doc-b",
            url="https://official.example.test/b",
            quote=REJECT_QUOTE,
            text="Ancient Box",
            relation="contradicts",
            scope="about_the_world",
            kind="contradictory",
        ),
    )
    assert len({row["proposition_id"] for row in dotted.claims}) == 2

    folded = _two_lens_result(
        tmp_path / "folded",
        suffix="125-fold",
        librarian=_envelope(
            source_id="doc-a",
            url="https://official.example.test/a",
            quote=SUPPORT_QUOTE,
            text="The rotation removes Ancient Box.",
            relation="supports",
            scope="about_the_world",
        ),
        red_team=_envelope(
            source_id="doc-b",
            url="https://official.example.test/b",
            quote=REJECT_QUOTE,
            text="  THE   rotation removes Ancient Box. ",
            relation="contradicts",
            scope="about_the_world",
            kind="contradictory",
        ),
    )
    assert len({row["proposition_id"] for row in folded.claims}) == 1


def test_receipt_and_record_report_proposition_metrics(tmp_path: Path) -> None:
    quote = "The retained document states the finding."
    from research_swarm.provider import ScriptedProvider

    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "source-a",
                        "https://example.com/primary",
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("claim-a", "source-a", quote, quote)],
            )
        ],
        resolved_model="grok-4.6",
    )
    root = tmp_path / "archive"
    ensure_minimal_roster_profile(root)
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
        },
        idempotency_key="issue-125-receipt",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    archive = service.catalog.archive(started["run_id"])
    record = archive.read_json("final/research-record.v1.json")
    receipt = archive.read_json("final/run-receipt.v1.json")
    for payload in (record, receipt):
        metrics = payload["propositions"]
        assert metrics["normalization"] == "exact-text-scope.v1"
        assert metrics["observations"] == 1
        assert metrics["unique_propositions"] == 1
        assert metrics["contested_propositions"] == 0
    assert record["claims"][0]["proposition_id"]
    assert record["claims"][0]["claim_id"]


def test_build_research_record_keeps_observations_and_reports_metrics() -> None:
    payload = _result()
    payload["claims"] = [
        {
            "claim_id": "claim:m1:1",
            "text": "Same proposition.",
            "claim_type": "material",
            "temporal_scope": "not_time_sensitive",
            "owner_branch_id": "branch:roster:m1",
        },
        {
            "claim_id": "claim:m2:1",
            "text": "Same proposition.",
            "claim_type": "material",
            "temporal_scope": "not_time_sensitive",
            "owner_branch_id": "branch:roster:m2",
        },
    ]
    payload["evidence"] = [
        {
            "claim_id": "claim:m1:1",
            "disposition": "adopt",
            "scope": "about_the_world",
            "source_id": "source:a",
            "evidence_relation": "supports",
        },
        {
            "claim_id": "claim:m2:1",
            "disposition": "reject",
            "scope": "about_the_world",
            "source_id": "source:b",
            "evidence_relation": "contradicts",
        },
    ]
    payload["ledger_revisions"] = [
        {"claim_id": "claim:m1:1", "disposition": "adopt"},
        {"claim_id": "claim:m2:1", "disposition": "reject"},
    ]
    record = build_research_record(
        payload,
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    assert len(record["claims"]) == 2
    assert record["propositions"] == {
        "normalization": "exact-text-scope.v1",
        "observations": 2,
        "unique_propositions": 1,
        "contested_propositions": 1,
    }
    assert len({row["proposition_id"] for row in record["claims"]}) == 1
