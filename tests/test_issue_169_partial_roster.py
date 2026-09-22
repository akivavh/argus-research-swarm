"""Partial roster delivery on seal (issue #169).

A CLIENT_SELECTED panel that loses a member after the empty-lens cap must
still terminate COMPLETED, but the receipt, capability_usage, get_research,
report.md and brief.md have to say so. Delivery is MERGED branches versus
the sealed roster, never completed attempts.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.research_record import render_brief, render_report
from research_swarm.roster_delivery import (
    ROSTER_DELIVERY_SCHEMA,
    derive_roster_delivery,
    roster_partial_notice,
)
from research_swarm.service import ResearchService
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _hollow_envelope,
)
from tests.test_dynamic_controller import claim, output, source
from tests.test_issue_165_empty_lens_resume import _QUOTE


def _merged_envelope(
    url: str,
    quote: str,
    *,
    source_id: str = "lib-lead",
    claim_id: str = "policy",
) -> dict[str, Any]:
    """Merged lens without provider artifacts, so finalize can stay COMPLETED."""

    return {
        "output": output(
            sources=[
                source(
                    source_id,
                    url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim(claim_id, source_id, quote, quote)],
        ),
        "num_turns": 2,
    }

_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "issue169_rs_01M30A1HWJTHW9C8RQCP0HJN51.json"
)


def _scripted_partial(tmp_path: Path):
    return _execute_two_member_panel(
        tmp_path,
        suffix="issue-169-partial",
        script={
            "branch:roster:librarian": [
                _merged_envelope(
                    "https://example.com/issue-169-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
            ],
        },
    )


def _scripted_full(tmp_path: Path):
    return _execute_two_member_panel(
        tmp_path,
        suffix="issue-169-full",
        script={
            "branch:roster:librarian": [
                _merged_envelope(
                    "https://example.com/issue-169-full-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _merged_envelope(
                    "https://example.com/issue-169-full-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                )
            ],
        },
    )


def _seal(
    tmp_path: Path,
    result: Any,
    *,
    preset: dict[str, Any] | None = None,
) -> tuple[ResearchService, Any, str, dict[str, Any]]:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        result.request,
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    payload = result.to_dict()
    payload["run_id"] = run.run_id
    if preset is not None:
        request = dict(payload.get("request") or {})
        request["preset"] = preset
        payload["request"] = request
    service._finalize(run.run_id, result.state, payload, lease.fencing_token)
    terminal = catalog.get_run(run.run_id, "owner", "codex")
    report = base64.b64decode(
        service.read_artifact(run.run_id, "report-md")["data_base64"]
    ).decode("utf-8")
    receipt = json.loads(
        base64.b64decode(
            service.read_artifact(run.run_id, "run-receipt-v1")["data_base64"]
        )
    )
    return service, terminal, report, receipt


def test_exhausted_lens_seals_roster_delivery_and_banner(tmp_path: Path) -> None:
    result, _ = _scripted_partial(tmp_path / "run")
    assert result.state == "COMPLETED"
    service, terminal, report, receipt = _seal(
        tmp_path / "seal",
        result,
        preset={
            "preset_id": "everyday-decision",
            "version": "1.0.3",
            "content_sha256": "a" * 64,
        },
    )
    assert terminal.state == "COMPLETED"

    delivery = receipt["roster_delivery"]
    assert delivery["schema_version"] == ROSTER_DELIVERY_SCHEMA
    assert delivery["declared"] == 2
    assert delivery["merged"] == 1
    lost = delivery["lost_members"]
    assert len(lost) == 1
    assert lost[0]["profile_id"].startswith("fixture-red-team-")
    assert lost[0]["branch_id"] == "branch:roster:red-team"
    assert lost[0]["role"] == "red-team"
    assert lost[0]["code"] == "INITIAL_PHASE_EMPTY"
    assert lost[0]["attempts"] == 3
    assert lost[0]["focus"] == "Pinned offline fixture focus."

    assert receipt["capability_usage"]["roster_delivery"] == delivery
    assert receipt["state"] == "COMPLETED"

    notice = roster_partial_notice(delivery)
    assert notice.startswith("ROSTER PARTIALLY DELIVERED: 1 of 2 members merged")
    assert "red-team" in notice
    assert "INITIAL_PHASE_EMPTY" in notice
    assert "after 3 attempts" in notice
    assert notice in report
    assert report.startswith("# Research result\n\n")
    assert "ROSTER PARTIALLY DELIVERED" in report.split("# Research result", 1)[1][:800]

    brief = base64.b64decode(
        service.read_artifact(receipt["run_id"], "brief-md")["data_base64"]
    ).decode("utf-8")
    assert brief.startswith("# Brief\n\n")
    assert notice in brief
    assert "red-team" in brief

    got = service.get_research(receipt["run_id"])
    assert got["state"] == "COMPLETED"
    assert got["roster_delivery"] == delivery
    assert got["roster_partial_notice"] == notice
    assert "failed_branches" not in got


def test_full_panel_lost_members_empty_and_no_banner(tmp_path: Path) -> None:
    result, _ = _scripted_full(tmp_path / "run")
    service, terminal, report, receipt = _seal(tmp_path / "seal", result)
    assert terminal.state == "COMPLETED"
    assert receipt["state"] == "COMPLETED"

    delivery = receipt["roster_delivery"]
    assert delivery["declared"] == 2
    assert delivery["merged"] == 2
    assert delivery["lost_members"] == []
    assert "ROSTER PARTIALLY DELIVERED" not in report
    assert receipt["capability_usage"]["roster_delivery"]["lost_members"] == []

    got = service.get_research(receipt["run_id"])
    assert got["roster_delivery"]["lost_members"] == []
    assert "roster_partial_notice" not in got


def test_regression_fixture_rs_01M30A1HWJTHW9C8RQCP0HJN51() -> None:
    payload = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    sealed = {"members": payload["roster_members"]}
    delivery = derive_roster_delivery(payload, sealed_roster=sealed)
    assert delivery["declared"] == 4
    assert delivery["merged"] == 3
    assert len(delivery["lost_members"]) == 1
    lost = delivery["lost_members"][0]
    assert lost["profile_id"] == "claude-context-delta-comunidad-20260920"
    assert lost["branch_id"] == "branch:roster:comunidad"
    assert lost["role"] == "comunidad"
    assert lost["code"] == "INITIAL_PHASE_EMPTY"
    assert lost["attempts"] == 3
    notice = roster_partial_notice(delivery)
    assert "comunidad" in notice
    assert "3 of 4" in notice
    assert payload["state"] == "COMPLETED"
    # Three COMPLETED attempts exist; delivery still keys off MERGED vs roster.
    assert sum(1 for row in payload["attempts"] if row.get("status") == "COMPLETED") == 3


def test_brief_and_report_name_role_not_only_id() -> None:
    delivery = {
        "schema_version": ROSTER_DELIVERY_SCHEMA,
        "declared": 4,
        "merged": 3,
        "lost_members": [
            {
                "profile_id": "everyday-decision-constraints",
                "branch_id": "branch:roster:constraints",
                "role": "constraints",
                "focus": "Compatibility, legality and safety constraints.",
                "code": "INITIAL_PHASE_EMPTY",
                "attempts": 3,
            }
        ],
    }
    notice = roster_partial_notice(delivery)
    missing = notice.split("missing:", 1)[1]
    assert "constraints (" in missing
    assert "INITIAL_PHASE_EMPTY after 3 attempts" in missing
    record = {
        "state": "COMPLETED",
        "selection_mode": "CLIENT_SELECTED",
        "contract_emitted": True,
        "synthesis": {
            "recommendation": {
                "decision": "CONDITIONAL_YES",
                "summary": "Pick option A.",
            },
            "confidence": 0.4,
            "stop_reason": "budget",
        },
        "request": {},
        "claims": [],
        "sources": [],
        "followups": [],
        "limitations": [],
        "roster_partial_notice": notice,
        "inaccessible_audit_notice": (
            "DECLARED AUDIT SOURCE INACCESSIBLE: 1 target(s) (`source:seed:1`). "
            "This report is incomplete for those declared sources; see the run receipt."
        ),
    }
    report = render_report(record)
    assert report.startswith("# Research result\n\nDECLARED AUDIT SOURCE INACCESSIBLE:")
    assert notice in report
    brief = render_brief(record, language="es")
    assert brief.startswith("# Brief\n\n")
    assert "DECLARED AUDIT SOURCE INACCESSIBLE" in brief
    assert notice in brief
    assert "constraints" in brief
