"""Issue #78: continuation attempt ids must not collide with terminal rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.controller import (
    ControllerError,
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
    ResearchController,
)
from research_swarm.profiles import ProfileRegistry
from research_swarm.provider import ScriptedProvider
from research_swarm.roster import build_roster, derive_lens_origin
from research_swarm.service import ResearchService
from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE
from tests.test_client_selected_controller import (
    _librarian_envelope,
    _orphan_envelope,
    _script_by_branch,
)
from tests.test_dynamic_controller import claim, output, source
from tests.test_specialist_profiles import profile as make_profile


def _member(snapshot: dict[str, Any], member_id: str, focus: str) -> dict[str, Any]:
    return {
        "member_id": member_id,
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
        "mission": snapshot["mission"],
        "focus": focus,
        "starter_queries": ["offline query"],
        "lens_origin": derive_lens_origin(snapshot.get("provenance")),
        "sharpened": focus != snapshot["mission"],
    }


def _panel_roster(
    root: Path,
    *,
    roster_id: str,
    first_focus: str,
    second_focus: str,
) -> dict[str, Any]:
    first = MINIMAL_ROSTER_PROFILE
    sibling = make_profile(
        profile_id="test-panel-sibling",
        version="1.0.0",
        capability="SOURCE_TRACE",
        required_inputs=[],
    )
    registry = ProfileRegistry(root / "profile-registry")
    try:
        registry.get(sibling["profile_id"], sibling["version"])
    except Exception:
        registry.register(sibling)
    return build_roster(
        roster_id=roster_id,
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member(first, "m1", first_focus),
            _member(sibling, "m2", second_focus),
        ],
        selection_reason="Offline two-member panel for continuation ids.",
        panel_non_substitutability_reason="Two methods, not interchangeable.",
    )


def _envelope(
    source_id: str,
    url: str,
    claim_id: str,
    text: str,
    *,
    parent: str | None = None,
    parent_claim_id: str | None = None,
) -> dict[str, Any]:
    row = claim(claim_id, source_id, text, text)
    row["parent_claim_id"] = parent_claim_id
    return output(
        sources=[
            source(
                source_id,
                url,
                parent=parent,
                kind="material",
                authority="primary_repository",
                access_state="retrieved",
            )
        ],
        claims=[row],
        summary=text,
        stop_reason="No novel useful next action remains.",
    )


def _service(tmp_path: Path, provider: ScriptedProvider) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="client",
        catalog=Catalog(root),
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )


def test_continue_sealed_panel_keeps_round_two_claims_and_distinct_attempt_ids(
    tmp_path: Path,
) -> None:
    script = _script_by_branch(
        {
            "branch:roster:m1": [
                _envelope(
                    "s1",
                    "https://example.com/r1-m1",
                    "c1",
                    "Round 1 member one finding.",
                ),
                _envelope(
                    "s3",
                    "https://example.com/r2-m1",
                    "c3",
                    "Round 2 member one finding.",
                ),
            ],
            "branch:roster:m2": [
                _envelope(
                    "s2",
                    "https://example.com/r1-m2",
                    "c2",
                    "Round 1 member two finding.",
                ),
                _envelope(
                    "s4",
                    "https://example.com/r2-m2",
                    "c4",
                    "Round 2 member two finding.",
                ),
            ],
        }
    )
    provider = ScriptedProvider(script, resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    roster1 = _panel_roster(
        service.root,
        roster_id="issue78-panel-r1",
        first_focus="Round 1 lens one.",
        second_focus="Round 1 lens two.",
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue78-r1",
        roster=roster1,
    )
    service.supervise(started["run_id"])
    round1 = service.get_research(started["run_id"], include_record=True)
    assert round1["state"] == "COMPLETED"
    parent_ids = {
        attempt.attempt_id
        for attempt in service.catalog.list_attempts(started["run_id"])
    }

    roster2 = _panel_roster(
        service.root,
        roster_id="issue78-panel-r2",
        first_focus="Prior-round followups for this lens only (2 items).",
        second_focus="Prior-round followups for this lens only (1 item).",
    )
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
            "mode": "PANEL",
        },
        idempotency_key="issue78-r2",
        roster=roster2,
    )
    service.supervise(continued["run_id"])
    round2 = service.get_research(continued["run_id"], include_record=True)
    assert round2["state"] == "COMPLETED", round2.get("result")
    record = round2["research_record"]
    texts = {str(row.get("text") or "") for row in record["claims"]}
    assert "Round 2 member one finding." in texts
    assert "Round 2 member two finding." in texts
    child_ids = {
        attempt.attempt_id
        for attempt in service.catalog.list_attempts(continued["run_id"])
    }
    assert child_ids
    assert parent_ids.isdisjoint(child_ids)


def test_continue_merges_child_source_linked_to_parent_source(tmp_path: Path) -> None:
    round1 = {
        "branch:roster:m1": _envelope(
            "parent-page",
            "https://example.com/parent-page",
            "c-parent",
            "Round 1 parent page finding.",
        ),
        "branch:roster:m2": _envelope(
            "r1-m2",
            "https://example.com/r1-m2",
            "c-m2-r1",
            "Round 1 member two finding.",
        ),
    }
    round2_m2 = _envelope(
        "r2-m2",
        "https://example.com/r2-m2",
        "c-m2-r2",
        "Round 2 member two finding.",
    )

    def script(invocation: Any) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if invocation.prior_research_record is None:
            return round1[branch_id]
        if branch_id == "branch:roster:m2":
            return round2_m2
        prior_ids = [
            str(row.get("source_id"))
            for row in (invocation.prior_research_record.get("sources") or [])
            if row.get("source_id")
        ]
        parent_id = next(item for item in prior_ids if "parent-page" in item)
        prior_claims = [
            str(row.get("claim_id"))
            for row in (invocation.prior_research_record.get("claims") or [])
            if row.get("claim_id")
        ]
        parent_claim = next(
            item for item in prior_claims if "c-parent" in item or "parent" in item
        )
        return _envelope(
            "child-follow",
            "https://example.com/child-follow",
            "c-child",
            "Round 2 child cites the parent page.",
            parent=parent_id,
            parent_claim_id=parent_claim,
        )

    provider = ScriptedProvider(script, resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    roster1 = _panel_roster(
        service.root,
        roster_id="issue78-lineage-r1",
        first_focus="Round 1 lens one.",
        second_focus="Round 1 lens two.",
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue78-lineage-r1",
        roster=roster1,
    )
    service.supervise(started["run_id"])
    round1 = service.get_research(started["run_id"], include_record=True)
    assert round1["state"] == "COMPLETED"
    round1_source_ids = [
        row.get("source_id") for row in (round1["research_record"].get("sources") or [])
    ]

    roster2 = _panel_roster(
        service.root,
        roster_id="issue78-lineage-r2",
        first_focus="Prior-round followups for this lens only.",
        second_focus="Prior-round followups for this lens only.",
    )
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
            "mode": "PANEL",
        },
        idempotency_key="issue78-lineage-r2",
        roster=roster2,
    )
    service.supervise(continued["run_id"])
    round2 = service.get_research(continued["run_id"], include_record=True)
    assert round2["state"] == "COMPLETED", round2.get("result")
    record = round2["research_record"]
    texts = {str(row.get("text") or "") for row in record["claims"]}
    assert "Round 2 child cites the parent page." in texts
    parent_source_id = next(
        item for item in round1_source_ids if item and "parent-page" in item
    )
    child_row = next(
        row
        for row in record["sources"]
        if row.get("parent_source_id") == parent_source_id
    )
    assert child_row.get("source_id")
    parent_ids = {row.get("source_id") for row in record["sources"]}
    assert parent_source_id in parent_ids
    round2_invocations = [
        item
        for item in provider.invocations
        if item.run_id == continued["run_id"]
    ]
    assert round2_invocations
    known_ids = {
        str(row.get("source_id"))
        for invocation in round2_invocations
        for row in invocation.known_sources
    }
    assert parent_source_id in known_ids
    child_claim = next(
        row
        for row in record["claims"]
        if "Round 2 child cites the parent page." in str(row.get("text") or "")
    )
    assert child_claim.get("parent_claim_id")
    round1_claim_ids = {
        row.get("claim_id") for row in (round1["research_record"].get("claims") or [])
    }
    assert child_claim.get("parent_claim_id") in round1_claim_ids


def test_continue_still_rejects_parent_source_absent_from_prior_and_run(
    tmp_path: Path,
) -> None:
    ghost = "source:invented-nowhere"
    script = _script_by_branch(
        {
            "branch:roster:m1": [
                _envelope(
                    "source:r1-m1",
                    "https://example.com/r1-m1",
                    "c-r1-m1",
                    "Round 1 member one finding.",
                ),
                _envelope(
                    "source:r2-m1",
                    "https://example.com/r2-m1",
                    "c-r2-m1",
                    "Round 2 cites a ghost parent.",
                    parent=ghost,
                ),
                _envelope(
                    "source:r2-m1-retry",
                    "https://example.com/r2-m1-retry",
                    "c-r2-m1-retry",
                    "Retry still cites a ghost parent.",
                    parent=ghost,
                ),
            ],
            "branch:roster:m2": [
                _envelope(
                    "source:r1-m2",
                    "https://example.com/r1-m2",
                    "c-r1-m2",
                    "Round 1 member two finding.",
                ),
                _envelope(
                    "source:r2-m2",
                    "https://example.com/r2-m2",
                    "c-r2-m2",
                    "Round 2 member two finding.",
                ),
            ],
        }
    )
    provider = ScriptedProvider(script, resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    roster1 = _panel_roster(
        service.root,
        roster_id="issue78-ghost-r1",
        first_focus="Round 1 lens one.",
        second_focus="Round 1 lens two.",
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue78-ghost-r1",
        roster=roster1,
    )
    service.supervise(started["run_id"])
    assert service.get_research(started["run_id"])["state"] == "COMPLETED"

    roster2 = _panel_roster(
        service.root,
        roster_id="issue78-ghost-r2",
        first_focus="Prior-round followups for this lens only.",
        second_focus="Prior-round followups for this lens only.",
    )
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
            "mode": "PANEL",
        },
        idempotency_key="issue78-ghost-r2",
        roster=roster2,
    )
    service.supervise(continued["run_id"])
    round2 = service.get_research(continued["run_id"])
    failed = round2.get("result") or {}
    codes = {
        str(row.get("code"))
        for row in (failed.get("failed_branches") or [])
    }
    if not codes and isinstance(failed.get("error"), dict):
        codes.add(str(failed["error"].get("code")))
    assert "SOURCE_PARENT_MISSING" in codes, round2.get("result")


def test_forced_terminal_attempt_id_fails_closed_before_provider() -> None:
    provider = ScriptedProvider([], resolved_model="grok-4.6")
    controller = ResearchController(provider)
    result = ControllerResult(
        run_id="run-collision",
        request={"question": "q", "deliverable": "d"},
    )
    branch = DynamicBranch(
        branch_id="branch:principal",
        parent_branch_id=None,
        capability="DISCOVERY",
        objective="Find the official policy.",
        idempotency_key="branch-key:principal",
    )
    result.branches = [branch]
    planned_id = ResearchController._attempt_id(result, branch, 1)
    result.attempts.append(
        DynamicAttempt(
            attempt_id=planned_id,
            branch_id="branch:ghost",
            session_id="session-ghost",
            status="COMPLETED",
            finished_at="2026-09-04T00:00:00Z",
            outcome={"staged": False, "summary": "prior", "stop_reason": "done"},
            idempotency_key="attempt-key:ghost",
            resolved_model="grok-4.6",
        )
    )
    with pytest.raises(ControllerError) as caught:
        controller._new_attempt(result, branch)
    assert caught.value.code == "ATTEMPT_ID_COLLISION"
    assert provider.invocations == []


def test_supervisor_death_after_workers_seals_staged_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = ScriptedProvider(
        _script_by_branch(
            {
                "branch:roster:m1": [
                    _envelope(
                        "s1",
                        "https://example.com/sealed-output",
                        "c1",
                        "Worker finished before the supervisor died.",
                    )
                ],
                "branch:roster:m2": [
                    _envelope(
                        "s2",
                        "https://example.com/sealed-sibling",
                        "c2",
                        "Sibling also finished.",
                    )
                ],
            }
        ),
        resolved_model="grok-4.6",
    )
    service = _service(tmp_path, provider)
    roster = _panel_roster(
        service.root,
        roster_id="issue78-death-panel",
        first_focus="Survive the seal.",
        second_focus="Sibling must not be required.",
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue78-death",
        roster=roster,
    )
    original = service.catalog.save_controller_checkpoint
    injected = False

    def die_after_staged(
        run_id: str,
        checkpoint: dict[str, Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        nonlocal injected
        saved = original(run_id, checkpoint, *args, **kwargs)
        attempts = checkpoint.get("attempts") or []
        if not injected and checkpoint.get("staged_results") and any(
            item.get("status") == "COMPLETED" for item in attempts
        ):
            injected = True
            raise RuntimeError("injected supervisor death after workers")
        return saved

    monkeypatch.setattr(
        service.catalog, "save_controller_checkpoint", die_after_staged
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "FAILED"
    result = terminal["result"]
    assert result["error"]["code"] == "SUPERVISOR_FAILED"
    assert result.get("staged_results") or result.get("attempt_outputs")
    checkpoint = service.catalog.load_checkpoint(started["run_id"], "owner", "client")
    assert checkpoint["state"] == "FAILED"
    assert checkpoint["completed_at"] == result["completed_at"]
    assert checkpoint["completed_at"]
    log = (service.catalog.archive(started["run_id"]).path / "runtime/supervisor.log").read_text(encoding="utf-8")
    assert "Traceback (most recent call last)" in log
    assert "die_after_staged" in log
    assert "injected supervisor death after workers" in log
    assert service.verify_run(started["run_id"])["valid"] is True


def test_catalog_source_parent_miss_after_retrieval_does_not_empty_the_seal(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(
        _script_by_branch(
            {
                "branch:roster:m1": [
                    _orphan_envelope("https://example.test/orphan"),
                    _librarian_envelope(
                        "https://example.com/repaired",
                        "The repaired source is bound to a registered parent.",
                    ),
                ],
                "branch:roster:m2": [
                    _librarian_envelope(
                        "https://example.com/sibling",
                        "Sibling paper remains the official policy.",
                    )
                ],
            }
        ),
        resolved_model="grok-4.6",
    )
    service = _service(tmp_path, provider)
    roster = _panel_roster(
        service.root,
        roster_id="issue78-orphan-panel",
        first_focus="Orphan then repair.",
        second_focus="Sibling stays.",
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue78-orphan",
        roster=roster,
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"], include_record=True)
    assert terminal["state"] == "COMPLETED", terminal.get("result")
    error = (terminal.get("result") or {}).get("error") or {}
    assert error.get("code") != "SUPERVISOR_FAILED"
    texts = {
        str(row.get("text") or "")
        for row in terminal["research_record"]["claims"]
    }
    assert "Sibling paper remains the official policy." in texts
    assert "The repaired source is bound to a registered parent." in texts
