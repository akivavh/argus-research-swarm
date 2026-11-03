"""Brief counts and source times name their canonical population/provenance."""

from __future__ import annotations

from copy import deepcopy

import pytest

from research_swarm.research_record import build_research_record, render_brief, render_report


HOST_RECORDED_AT = "2026-11-02T15:20:07.135410Z"


def _result() -> dict:
    return {
        "run_id": "rs_brief_provenance",
        "claims": [
            {"claim_id": "c1", "text": "Check the retained changelog.", "source_id": "s1"},
            {"claim_id": "c2", "text": "A second claim needs a check."},
            {"claim_id": "c3", "text": "The remaining claim is unknown."},
        ],
        "sources": [
            {
                "source_id": "s1",
                "url": "https://docs.example/changelog",
                "observed_at": "2026-11-02T15:22:00Z",
                "access_state": "retrieved",
            }
        ],
        "ledger_revisions": [
            {"claim_id": "c1", "disposition": "followup_required"},
            {"claim_id": "c2", "disposition": "followup_required"},
            {"claim_id": "c3", "disposition": "unknown"},
        ],
        "followups": [
            {"claim_id": "c1", "state": "requested", "exact_action": "Verify the page."},
            {"state": "requested", "exact_action": "Resolve the non-claim gap."},
            {"claim_id": "c3", "state": "resolved", "exact_action": "Already checked."},
        ],
    }


def _contract() -> dict:
    return {
        "synthesis": {
            "confidence": 0.0,
            "stop_reason": "Bounded fixture.",
            "claims": [
                {"claim_id": "c1", "disposition": "followup_required"},
                {"claim_id": "c3", "disposition": "unknown"},
            ],
            "recommendation": {
                "decision": "EVIDENCE_LEDGER_RESULT",
                "summary": "Evidence ledger: 1 follow-up required, 1 unknown.",
            },
        }
    }


def _record(result: dict, **kwargs: object) -> dict:
    return build_research_record(
        result,
        state="COMPLETED",
        contract_document=_contract(),
        failure_notice="",
        inaccessible_audit_notice="",
        **kwargs,
    )


def test_brief_names_contract_record_and_followup_populations() -> None:
    brief = render_brief(_record(_result()), language="en")

    assert "Contract synthesis (2 claims):" in brief
    assert "Evidence ledger: 1 follow-up required, 1 unknown." in brief
    assert "Record claim rows (3): 2 follow-up required, 1 unknown." in brief
    assert "Retained follow-up entries: 3; requested actions: 2." in brief
    assert "\n\n2 follow-up required, 1 unknown." not in brief
    assert "Resolve the non-claim gap." in brief
    assert "Already checked." not in brief


def test_future_observation_is_retained_but_explicitly_unverified() -> None:
    result = _result()
    original = deepcopy(result)
    record = _record(result, host_recorded_at=HOST_RECORDED_AT)

    assert result == original
    assert record["sources"][0]["observed_at"] == "2026-11-02T15:22:00Z"
    assert record["sources"][0]["observed_at_provenance"] == {
        "basis": "worker_assertion",
        "precision": "timestamp",
        "status": "future",
    }
    assert record["source_time_provenance"] == {
        "host_recorded_at": HOST_RECORDED_AT,
        "future_tolerance_seconds": 0,
    }
    assert any("SOURCE_OBSERVED_AT_FUTURE" in item and "s1" in item for item in record["warnings"])
    brief = render_brief(record, language="en")
    row = next(line for line in brief.splitlines() if line.startswith("| Check the retained"))
    assert "unverified future observation" in row
    assert "2026-11-02T15:22:00Z" in row
    assert "Source date / reported observation" in brief
    assert "SOURCE_OBSERVED_AT_FUTURE" in brief.split("## Not verified", 1)[1]
    assert "SOURCE_OBSERVED_AT_FUTURE s1" in render_report(record)


@pytest.mark.parametrize(
    ("observed_at", "precision", "status"),
    [
        ("2026-11-02", "date", "date_only"),
        ("2026-11-02T16:19:00+01:00", "timestamp", "not_future"),
        ("2026-11-02T15:20:07.135410Z", "timestamp", "not_future"),
        ("2026-11-02T15:20:07.135411Z", "timestamp", "future"),
        ("2026-11-02T15:22:00", "timestamp", "timezone_missing"),
    ],
)
def test_observation_precision_and_clock_boundary(
    observed_at: str, precision: str, status: str
) -> None:
    result = _result()
    result["sources"][0]["observed_at"] = observed_at
    record = _record(result, host_recorded_at=HOST_RECORDED_AT)

    provenance = record["sources"][0]["observed_at_provenance"]
    assert provenance["precision"] == precision
    assert provenance["status"] == status
    assert record["sources"][0]["observed_at"] == observed_at
    if precision == "date":
        assert "2026-11-02T00:00" not in render_brief(record, language="en")


def test_publication_date_remains_separate_from_observation_clock() -> None:
    result = _result()
    result["sources"][0].update(
        observed_at="2026-11-02T15:19:00Z",
        published_at="2027-01-01",
        declaration_kind="local_source",
        payload_kind="host_local_source_snapshot",
        local_source_captured_at="2026-11-02T15:19:00Z",
    )
    record = _record(result, host_recorded_at=HOST_RECORDED_AT)

    assert record["sources"][0]["published_at"] == "2027-01-01"
    assert record["sources"][0]["observed_at_provenance"]["basis"] == "host_capture"
    assert record["sources"][0]["observed_at_provenance"]["status"] == "not_future"
    assert not any("SOURCE_OBSERVED_AT_FUTURE" in item for item in record["warnings"])
    brief = render_brief(record, language="en")
    assert "Published: 2027-01-01" in brief
    assert "Host capture: 2026-11-02T15:19:00Z" in brief


def test_seed_identity_and_verified_bytes_do_not_certify_the_observation_time() -> None:
    result = _result()
    result["sources"][0].update(declaration_kind="seed_url", origin_bytes_verified=True)
    record = _record(result, host_recorded_at=HOST_RECORDED_AT)

    assert record["sources"][0]["observed_at_provenance"]["basis"] == "reported_observation"
    assert "Host capture:" not in render_brief(record, language="en")
    assert "unverified future observation" in render_brief(record, language="en")


def test_projection_uses_a_host_clock_when_none_is_injected() -> None:
    record = _record(_result())
    assert record["source_time_provenance"]["host_recorded_at"].endswith("Z")

