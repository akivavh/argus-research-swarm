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
from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.research_record import render_brief, render_report
from research_swarm.retention import RetentionStore
from research_swarm.roster_delivery import (
    ROSTER_DELIVERY_SCHEMA,
    derive_roster_delivery,
    roster_partial_notice,
)
from research_swarm.service import ResearchService
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _execute_two_member_panel_catalog,
    _hollow_envelope,
    _lookup,
    _script_by_branch,
)
from tests.test_dynamic_controller import claim, output, profile_sink, source
from tests.test_issue_165_empty_lens_resume import _QUOTE
from tests.test_specialist_profiles import profile as candidate_profile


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


def _preset_partial(tmp_path: Path, suffix: str = "issue-169-preset"):
    return _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
        preset=True,
        script={
            "branch:roster:librarian": [
                _merged_envelope(
                    "https://example.com/issue-169-preset-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
            ],
        },
    )


def _partial_binding(pending: Any, answer: str) -> dict[str, Any]:
    return {
        "schema_version": "research-input-binding.v1",
        "input_id": f"input:test:{pending.request_id}",
        "request_id": pending.request_id,
        "kind": "PARTIAL_ROSTER",
        "response": {"answer": answer},
        "state": "BOUND",
        "supplied_at": "2026-09-22T00:00:00Z",
    }


def _resume_preset_panel(
    tmp_path: Path,
    result: Any,
    *,
    suffix: str,
    script: dict[str, list[Any]],
    bindings: tuple[dict[str, Any], ...],
) -> tuple[Any, Any]:
    librarian = candidate_profile(
        profile_id=f"fixture-librarian-{suffix}",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id=f"fixture-red-team-{suffix}",
        capability="ADVERSARIAL_CHECK",
    )
    provider = ScriptedProvider(_script_by_branch(script))
    resumed = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        result.request,
        result.run_id,
        checkpoint=result.to_dict(),
        input_bindings=bindings,
    )
    return resumed, provider


def test_preset_exhaustion_pauses_partial_roster(tmp_path: Path) -> None:
    result, provider = _preset_partial(tmp_path)
    assert result.state == "WAITING_FOR_INPUT"
    pending = [row for row in result.pending_input_requests if str(row.kind) == "PARTIAL_ROSTER"]
    assert len(pending) == 1
    assert "accept_partial" in pending[0].prompt
    assert "retry_member" in pending[0].prompt
    assert "red-team" in pending[0].prompt
    red = next(b for b in result.branches if b.branch_id == "branch:roster:red-team")
    assert red.status == "WAITING_FOR_INPUT"
    assert not any(row.get("branch_id") == "branch:roster:red-team" for row in result.failed_branches)
    assert len(_red_invocations(provider)) == 5


def _red_invocations(provider: Any) -> list[Any]:
    return [
        item
        for item in provider.invocations
        if item.branch["branch_id"] == "branch:roster:red-team"
    ]


def test_accept_partial_seals_lost_member(tmp_path: Path) -> None:
    suffix = "issue-169-accept"
    waiting, _ = _preset_partial(tmp_path / "run", suffix=suffix)
    pending = next(
        row for row in waiting.pending_input_requests if str(row.kind) == "PARTIAL_ROSTER"
    )
    resumed, _ = _resume_preset_panel(
        tmp_path / "resume",
        waiting,
        suffix=suffix,
        script={
            "branch:roster:librarian": [],
            "branch:roster:red-team": [],
        },
        bindings=(_partial_binding(pending, "accept_partial"),),
    )
    assert resumed.state == "COMPLETED"
    red = next(b for b in resumed.branches if b.branch_id == "branch:roster:red-team")
    assert red.status == "BLOCKED"
    assert any(
        row.get("branch_id") == "branch:roster:red-team"
        and row.get("code") == "INITIAL_PHASE_EMPTY"
        for row in resumed.failed_branches
    )
    _service, _terminal, report, receipt = _seal(tmp_path / "seal", resumed)
    delivery = receipt["roster_delivery"]
    assert delivery["declared"] == 2
    assert delivery["merged"] == 1
    assert delivery["lost_members"][0]["role"] == "red-team"
    assert "ROSTER PARTIALLY DELIVERED" in report


def test_retry_member_relaunches_only_that_lens(tmp_path: Path) -> None:
    suffix = "issue-169-retry"
    waiting, first = _preset_partial(tmp_path / "run", suffix=suffix)
    pending = next(
        row for row in waiting.pending_input_requests if str(row.kind) == "PARTIAL_ROSTER"
    )
    resumed, provider = _resume_preset_panel(
        tmp_path / "resume",
        waiting,
        suffix=suffix,
        script={
            "branch:roster:librarian": [],
            "branch:roster:red-team": [
                _merged_envelope(
                    "https://example.com/issue-169-retry-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                )
            ],
        },
        bindings=(_partial_binding(pending, "retry_member"),),
    )
    assert resumed.state == "COMPLETED"
    red = next(b for b in resumed.branches if b.branch_id == "branch:roster:red-team")
    assert red.status == "MERGED"
    assert not any(row.get("branch_id") == "branch:roster:red-team" for row in resumed.failed_branches)
    assert len(_red_invocations(provider)) == 1
    assert len(_red_invocations(first)) == 5
    _service, _terminal, report, receipt = _seal(tmp_path / "seal", resumed)
    assert receipt["roster_delivery"]["lost_members"] == []
    assert "ROSTER PARTIALLY DELIVERED" not in report


def test_without_preset_exhaustion_still_completes_partial(tmp_path: Path) -> None:
    result, _ = _scripted_partial(tmp_path / "run")
    assert result.state == "COMPLETED"
    red = next(b for b in result.branches if b.branch_id == "branch:roster:red-team")
    assert red.status == "BLOCKED"
    assert not any(str(row.kind) == "PARTIAL_ROSTER" for row in result.pending_input_requests)


def test_provide_and_resume_dispatch_accept_partial(tmp_path: Path) -> None:
    launches: list[str] = []
    result, _, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path,
        suffix="issue-169-provide",
        preset=True,
        script={
            "branch:roster:librarian": [
                _merged_envelope(
                    "https://example.com/issue-169-provide-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
            ],
        },
    )
    assert result.state == "WAITING_FOR_INPUT"
    catalog.update_run(
        run_id,
        state="WAITING_FOR_INPUT",
        owner_id="owner",
        client_id="client",
    )
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        catalog=catalog,
        launcher=launches.append,
    )
    pending = [
        row
        for row in catalog.list_pending_input_requests(
            run_id, owner_id="owner", client_id="client"
        )
        if row.get("kind") == "PARTIAL_ROSTER"
    ]
    assert len(pending) == 1
    bound = service.provide_research_input(
        run_id,
        {
            "request_id": pending[0]["request_id"],
            "response": {"answer": "accept_partial"},
        },
        idempotency_key="bind-partial",
    )
    assert bound["input"]["kind"] == "PARTIAL_ROSTER"
    assert service.get_research(run_id)["state"] == "PAUSED"
    resumed = service.resume_research(run_id, idempotency_key="resume-partial")
    assert launches == [run_id]
    assert resumed["run_id"] == run_id
