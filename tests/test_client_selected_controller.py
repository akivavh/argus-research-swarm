"""Offline CLIENT_SELECTED controller wiring (no live provider calls)."""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.contracts.compiler import (
    CompilationError,
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.shared_v1 import ContractValidationError
from research_swarm.controller import (
    ROSTER_ROOT_BRANCH_ID,
    ResearchController,
    rewrite_registered_parent_ids,
)
from research_swarm.lots import BATCHES_SYNTHESIS_BRANCH_ID
from research_swarm.models import CatalogError
from research_swarm.provider import ProviderInvocation, ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster, derive_lens_origin
from research_swarm.service import ResearchService, _ledger_sources_section
from tests.test_dynamic_controller import (
    artifact,
    output,
    profile_sink,
    proposal,
    qualified_profile,
    request,
    source,
    claim,
)
from tests.test_specialist_profiles import profile as candidate_profile


def _member_from_snapshot(snapshot: dict[str, Any], *, member_id: str) -> dict[str, Any]:
    focus = "Pinned offline fixture focus."
    return {
        "member_id": member_id,
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
        "mission": snapshot["mission"],
        "focus": focus,
        "starter_queries": ["offline client-selected query"],
        "lens_origin": derive_lens_origin(snapshot.get("provenance")),
        "sharpened": focus != snapshot["mission"],
    }


def _lookup(snapshots: dict[tuple[str, str], dict[str, Any]]):
    def lookup(profile_id: str, version: str, content_sha256: str) -> dict[str, Any]:
        snapshot = snapshots[(profile_id, version)]
        assert snapshot["content_sha256"] == content_sha256
        return snapshot

    return lookup


def _script_by_branch(script: dict[str, list[Any]]):
    remaining = {key: list(value) for key, value in script.items()}
    lock = threading.Lock()

    def _next(invocation: ProviderInvocation) -> Any:
        branch_id = invocation.branch["branch_id"]
        with lock:
            queue = remaining[branch_id]
            if not queue:
                raise AssertionError(f"no scripted output left for {branch_id}")
            return queue.pop(0)

    return _next


def _librarian_envelope(
    url: str,
    quote: str,
    *,
    source_id: str = "lead",
    claim_id: str = "policy",
) -> dict[str, Any]:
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
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def _orphan_envelope(
    url: str,
    *,
    parent: str = "src:search:fernandes",
    source_id: str = "orphan",
    claim_id: str = "orphan-claim",
    quote: str = "Orphan cites a ghost parent.",
) -> dict[str, Any]:
    return {
        "output": output(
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
            claims=[claim(claim_id, source_id, quote, quote)],
        ),
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def _hollow_envelope(stop_reason: str = "in_progress") -> dict[str, Any]:
    return {"output": output(stop_reason=stop_reason)}


def _hollow_end_turn_envelope(stop_reason: str = "tooling") -> dict[str, Any]:
    """INITIAL_PHASE_EMPTY that the live Grok CLI records as a finished end_turn."""

    return {
        "output": output(
            stop_reason=stop_reason,
            summary="I'll fetch the contested pages next.",
        ),
        "num_turns": 1,
        "cli_stop_reasons": ["end_turn"],
    }


def _execute_three_member_panel(
    tmp_path: Path,
    *,
    suffix: str,
    script: dict[str, list[Any]] | Callable[[ProviderInvocation], Any],
    run_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[Any, ScriptedProvider]:
    librarian = candidate_profile(
        profile_id=f"fixture-librarian-{suffix}",
        capability="DISCOVERY",
    )
    tracer = candidate_profile(
        profile_id=f"fixture-tracer-{suffix}",
        capability="SOURCE_TRACE",
    )
    red_team = candidate_profile(
        profile_id=f"fixture-red-team-{suffix}",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(tracer, member_id="tracer"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Fixture panel for same-run parent alias rewrite.",
        panel_non_substitutability_reason=(
            "Discovery, source trace and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(
        script if callable(script) else _script_by_branch(script)
    )
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (tracer["profile_id"], tracer["version"]): tracer,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        payload if payload is not None else request(mode="AUTO"),
        run_id or f"run-client-selected-{suffix}",
        roster=roster,
    )
    return result, provider


def _execute_two_member_panel(
    tmp_path: Path,
    *,
    suffix: str,
    script: dict[str, list[Any]],
    run_id: str | None = None,
    preset: bool = False,
) -> tuple[Any, ScriptedProvider]:
    librarian = candidate_profile(
        profile_id=f"fixture-librarian-{suffix}",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id=f"fixture-red-team-{suffix}",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Fixture panel for incomplete-attempt wiring.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(_script_by_branch(script))
    panel_request = request(mode="AUTO")
    if preset:
        panel_request["preset"] = {
            "preset_id": "everyday-decision",
            "version": "1.0.3",
            "content_sha256": "a" * 64,
        }
    result = ResearchController(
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
        panel_request,
        run_id or f"run-client-selected-{suffix}",
        roster=roster,
    )
    return result, provider


def _execute_two_member_panel_catalog(
    tmp_path: Path,
    *,
    suffix: str,
    script: dict[str, list[Any]],
    wrap_checkpoint: Callable[
        [dict[str, Any], Callable[[Mapping[str, Any]], None]],
        None,
    ]
    | None = None,
    preset: bool = False,
) -> tuple[Any, ScriptedProvider, Catalog, str]:
    librarian = candidate_profile(
        profile_id=f"fixture-librarian-{suffix}",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id=f"fixture-red-team-{suffix}",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Fixture panel for catalog lifecycle isolation.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    catalog = Catalog(tmp_path / "catalog")
    retention = RetentionStore(tmp_path / "retention")
    panel_request = request(mode="AUTO")
    if preset:
        panel_request["preset"] = {
            "preset_id": "everyday-decision",
            "version": "1.0.3",
            "content_sha256": "a" * 64,
        }
    run = catalog.start_run(panel_request, "owner", "client", suffix)

    def profile_selection_sink(
        run_id: str,
        branch_id: str,
        attempt_id: str,
        snapshot: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        return dict(
            catalog.archive_profile_selection(
                run_id,
                branch_id,
                attempt_id,
                snapshot,
                reason,
                "owner",
                "client",
            )
        )

    def persist(item: Mapping[str, Any]) -> None:
        catalog.save_controller_checkpoint(
            run.run_id,
            item,
            owner_id="owner",
            client_id="client",
        )

    def checkpoint_sink(value: Mapping[str, Any]) -> None:
        payload = dict(value)
        if wrap_checkpoint is None:
            persist(payload)
            return
        wrap_checkpoint(payload, persist)

    provider = ScriptedProvider(_script_by_branch(script))
    result = ResearchController(
        provider,
        retention,
        profile_selection_sink=profile_selection_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        checkpoint_sink=checkpoint_sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(panel_request, run.run_id, roster=roster)
    return result, provider, catalog, run.run_id


def test_client_selected_panel_materializes_synthetic_root_and_member_sessions() -> None:
    librarian = candidate_profile(
        profile_id="fixture-librarian",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-two-member-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline controller wire for CLIENT_SELECTED panel.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "lead-1",
                        "https://example.com/policy",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/counter",
                        kind="contradictory",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode="AUTO"), "run-client-selected-panel", roster=roster)

    assert result.state == "COMPLETED"
    assert result.selection_mode == "CLIENT_SELECTED"
    assert result.roster_sha256 == roster["roster_sha256"]
    assert result.executed_topology == "PANEL"
    assert result.route_mode == "PANEL"
    root = next(branch for branch in result.branches if branch.branch_id == ROSTER_ROOT_BRANCH_ID)
    assert root.status == "STOPPED"
    assert root.physical_attempts == 0
    assert root.stop_reason is not None
    members = [branch for branch in result.branches if branch.parent_branch_id == root.branch_id]
    assert len(members) == 2
    assert {branch.capability for branch in members} == {"DISCOVERY", "ADVERSARIAL_CHECK"}
    assert len(provider.invocations) == 2
    assert all(
        invocation.branch["branch_id"] != ROSTER_ROOT_BRANCH_ID
        for invocation in provider.invocations
    )
    assert len(result.profile_selections) == 2
    assert all(attempt.role == "professional" for attempt in result.attempts)
    assert all(attempt.profile_ref is not None for attempt in result.attempts)
    question = "What does the current official policy establish?"
    assert root.objective == question
    for member in members:
        assert "Question:" not in member.objective
        assert question not in member.objective
        assert member.objective.endswith("Focus: Pinned offline fixture focus.")
        assert member.objective.startswith(
            "Assess methods against a reproducible checklist."
        )
    for invocation in provider.invocations:
        assert "Question:" not in invocation.branch["objective"]
        assert question not in invocation.branch["objective"]


def test_client_selected_panel_members_overlap_without_calibrated_capacity() -> None:
    """A client-owned panel does not wait for the 1/2/4/8 capacity ladder."""

    barrier = threading.Barrier(2, timeout=3)
    librarian = candidate_profile(
        profile_id="fixture-librarian-parallel",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-parallel",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-two-member-parallel-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that CLIENT_SELECTED members share one wave.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )

    def worker(invocation: Any) -> dict[str, Any]:
        barrier.wait()
        return output(
            sources=[
                source(
                    f"lead-{invocation.branch['branch_id']}",
                    "https://example.com/policy",
                    kind="material",
                    authority="primary_repository",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ]
        )

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
    ).execute(request(), "run-client-selected-parallel-wave", roster=roster)
    assert result.state == "COMPLETED"
    assert result.selection_mode == "CLIENT_SELECTED"
    assert len(provider.invocations) == 2
    started = sorted(
        attempt.started_at
        for attempt in result.attempts
        if attempt.branch_id != ROSTER_ROOT_BRANCH_ID
    )
    finished = sorted(
        attempt.finished_at
        for attempt in result.attempts
        if attempt.branch_id != ROSTER_ROOT_BRANCH_ID
    )
    assert started[0] <= started[1] <= finished[0]


def test_client_selected_ignores_worker_branch_proposals() -> None:
    snapshot = qualified_profile(capability="DISCOVERY")
    roster = build_roster(
        roster_id="offline-single-ignore-proposals",
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(snapshot, member_id="principal")],
        selection_reason="Offline proof that workers cannot change roster topology.",
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "lead-1",
                        "https://example.com/a",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                proposals=[
                    proposal(
                        "rogue-child",
                        ["lead-1"],
                        capability="ADVERSARIAL_CHECK",
                        objective="Invent a new roster member.",
                        why="Should be ignored under CLIENT_SELECTED.",
                    )
                ],
            )
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup({(snapshot["profile_id"], snapshot["version"]): snapshot}),
    ).execute(request(), "run-client-selected-no-proposals", roster=roster)

    assert result.state == "COMPLETED"
    assert len(result.branches) == 2  # synthetic root + one member
    assert all(branch.branch_id != "branch:rogue-child" for branch in result.branches)
    assert any("ignored worker branch_proposals" in warning for warning in result.warnings)
    assert len(provider.invocations) == 1


def test_legacy_dynamic_path_unchanged_without_roster() -> None:
    provider = ScriptedProvider([output()])
    result = ResearchController(provider).execute(request(), "run-legacy-no-roster")
    assert result.state == "COMPLETED"
    assert result.selection_mode == "LEGACY_DYNAMIC"
    assert result.roster_sha256 is None
    assert any(branch.branch_id == "branch:principal" for branch in result.branches)
    assert all(branch.branch_id != ROSTER_ROOT_BRANCH_ID for branch in result.branches)


def test_client_selected_continues_after_one_member_provider_failure() -> None:
    librarian = candidate_profile(
        profile_id="fixture-librarian-continue",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-continue",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-continue-after-failure",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that one failed member does not abort siblings.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    from research_swarm.provider import ProviderError

    provider = ScriptedProvider(
        [
            ProviderError("FETCH_403", "denied"),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/counter",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), "run-client-selected-continue", roster=roster)

    assert result.state == "COMPLETED"
    assert len(provider.invocations) == 2
    assert len(result.failed_branches) == 1
    assert sum(1 for attempt in result.attempts if attempt.status == "COMPLETED") == 1
    assert any(
        "CLIENT_SELECTED member(s) failed" in warning for warning in result.warnings
    )


def test_reconcile_identity_failure_does_not_wipe_sibling_lots() -> None:
    """Issue #32: input_too_large was marked ambiguous; reconcile then raised
    BLOCKED_MODEL_OR_TRACE and the supervisor replaced the whole result with
    a four-field FAILED (branches: 0) even though sibling lots had completed.
    """

    from research_swarm.provider import ProviderError, ScriptedProvider

    librarian = candidate_profile(
        profile_id="fixture-librarian-reconcile-wipe",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-reconcile-wipe",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-reconcile-must-not-wipe",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that reconcile identity failure preserves siblings.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )

    class ReconcileRaisesIdentity(ScriptedProvider):
        def reconcile(self, session_id: str, *, trace_dir: Path | None = None):
            raise ProviderError(
                "BLOCKED_MODEL_OR_TRACE",
                "trace must identify the sealed backend only, observed ['grok-4.6']",
            )

    provider = ReconcileRaisesIdentity(
        [
            ProviderError(
                "PROVIDER_INVOCATION_FAILED",
                "nonzero exit",
                ambiguous=True,
            ),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/counter",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), "run-reconcile-must-not-wipe", roster=roster)

    assert result.state == "COMPLETED"
    assert len(result.branches) >= 2
    assert len(result.failed_branches) == 1
    assert sum(1 for attempt in result.attempts if attempt.status == "COMPLETED") == 1


def test_client_selected_panel_preserves_siblings_when_one_source_parent_is_missing(
    tmp_path: Path,
) -> None:
    sibling_url = "https://example.com/counter"
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="orphan-parent",
        script={
            "branch:roster:librarian": [
                _orphan_envelope("https://example.test/orphan"),
                _orphan_envelope("https://example.test/orphan-retry"),
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    "Sibling paper remains the official policy.",
                    source_id="lead-2",
                    claim_id="sibling-claim",
                )
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert len(result.failed_branches) == 1
    assert result.failed_branches[0]["code"] == "SOURCE_PARENT_MISSING"
    librarian_attempts = [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:librarian"
    ]
    assert [attempt.status for attempt in librarian_attempts] == [
        "COMPLETED",
        "COMPLETED",
    ]
    assert librarian_attempts[1].retry_of_attempt_id == librarian_attempts[0].attempt_id
    blocked = librarian_attempts[1]
    assert blocked.outcome["staged"] is False
    assert blocked.outcome["branch_status"] == "BLOCKED"
    assert blocked.outcome["code"] == "SOURCE_PARENT_MISSING"
    assert blocked.outcome["merge_error"]["code"] == "SOURCE_PARENT_MISSING"
    assert (
        sum(
            1
            for attempt in result.attempts
            if attempt.status == "COMPLETED"
            and (attempt.outcome or {}).get("code") != "SOURCE_PARENT_MISSING"
        )
        == 1
    )
    assert any(source["url"] == sibling_url for source in result.sources)
    assert any(
        "CLIENT_SELECTED member(s) failed" in warning for warning in result.warnings
    )
    librarian_invocations = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:librarian"
    ]
    assert len(librarian_invocations) == 2
    assert librarian_invocations[0].incomplete_retry is False
    assert librarian_invocations[1].incomplete_retry is True
    assert librarian_invocations[1].contract_retry_code == "SOURCE_PARENT_MISSING"
    assert librarian_invocations[1].resume is False
    assert librarian_invocations[1].session_id != librarian_invocations[0].session_id
    red_invocations = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:red-team"
    ]
    assert red_invocations[0].session_id != librarian_invocations[0].session_id


def test_client_selected_missing_parent_retry_then_valid_merges(tmp_path: Path) -> None:
    retry_url = "https://example.com/orphan-repaired"
    quote = "The repaired source is bound to a registered parent."
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="orphan-retry-then-valid",
        script={
            "branch:roster:librarian": [
                _orphan_envelope("https://example.test/orphan-first"),
                _librarian_envelope(
                    retry_url,
                    quote,
                    source_id="repaired",
                    claim_id="repaired-claim",
                ),
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.com/sibling-ok",
                    "Sibling paper remains the official policy.",
                    source_id="lead-2",
                    claim_id="sibling-claim",
                )
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "SOURCE_PARENT_MISSING" for row in result.failed_branches
    )
    librarian_attempts = [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:librarian"
    ]
    assert [attempt.status for attempt in librarian_attempts] == [
        "COMPLETED",
        "COMPLETED",
    ]
    assert librarian_attempts[0].outcome["code"] == "SOURCE_PARENT_MISSING"
    assert librarian_attempts[1].retry_of_attempt_id == librarian_attempts[0].attempt_id
    assert any(source["url"] == retry_url for source in result.sources)
    assert any(item["text"] == quote for item in result.claims)
    librarian_invocations = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:librarian"
    ]
    assert librarian_invocations[1].incomplete_retry is True
    assert librarian_invocations[1].contract_retry_code == "SOURCE_PARENT_MISSING"


def test_client_selected_merge_unbound_attempt_is_dropped_from_contract_subset(
    tmp_path: Path,
) -> None:
    sibling_url = "https://example.com/counter-bound"
    quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="merge-unbound-subset",
        script={
            "branch:roster:librarian": [
                _orphan_envelope("https://example.test/orphan-bound"),
                _orphan_envelope("https://example.test/orphan-bound-retry"),
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead-2",
                                sibling_url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("sibling-claim", "lead-2", quote, quote)],
                    ),
                    "artifacts": [artifact("lead-2", sibling_url, quote)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert result.failed_branches[0]["code"] == "SOURCE_PARENT_MISSING"
    subset, _omitted = client_selected_representable_result(result)
    assert subset is not None
    compile_shared_contract(subset, artifact_root=tmp_path, verify_artifacts=False)
    assert any(item["url"] == sibling_url for item in subset.sources)
    blocked_id = result.failed_branches[0]["attempt_id"]
    assert all(attempt.attempt_id != blocked_id for attempt in subset.attempts)


def test_client_selected_panel_clears_invented_seed_parent_and_keeps_child(
    tmp_path: Path,
) -> None:
    url_child = "https://example.test/acmg-sf"
    url_sibling = "https://example.test/sibling-policy"
    quote = "ACMG SF remains a distinct actionability surface."
    sibling_quote = "Sibling lens retrieved official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="invented-seed-parent",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "child",
                                url_child,
                                parent="source:seed:lead-acmg-sf",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("acmg-claim", "child", quote, quote)],
                    ),
                    "artifacts": [artifact("child", url_child, quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead-2",
                                url_sibling,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim("sibling-claim", "lead-2", sibling_quote, sibling_quote)
                        ],
                    ),
                    "artifacts": [artifact("lead-2", url_sibling, sibling_quote)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "SOURCE_PARENT_MISSING" for row in result.failed_branches
    )
    child = next(item for item in result.sources if item["url"] == url_child)
    assert child["parent_source_id"] is None
    assert any(item["url"] == url_sibling for item in result.sources)
    assert any(
        row["parent_branch_id"] is not None or row["branch_id"] == ROSTER_ROOT_BRANCH_ID
        for row in result.branch_genealogy
    )
    librarian_row = next(
        row
        for row in result.branch_genealogy
        if row["branch_id"] == "branch:roster:librarian"
    )
    assert child["source_id"] in librarian_row["new_source_ids"]
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    graph_row = next(
        item
        for item in contract.document["source_graph"]
        if item["source_id"] == child["source_id"]
    )
    assert graph_row["parent_source_id"] is None


def test_client_selected_panel_still_blocks_numbered_seed_parent_missing(
    tmp_path: Path,
) -> None:
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="numbered-seed-parent",
        script={
            "branch:roster:librarian": [
                _orphan_envelope(
                    "https://example.test/orphan-numbered",
                    parent="source:seed:1",
                ),
                _orphan_envelope(
                    "https://example.test/orphan-numbered-retry",
                    parent="source:seed:1",
                    source_id="orphan-retry",
                    claim_id="orphan-retry-claim",
                ),
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.com/counter-numbered",
                    "Sibling paper remains the official policy.",
                    source_id="lead-2",
                    claim_id="sibling-claim",
                )
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert result.failed_branches[0]["code"] == "SOURCE_PARENT_MISSING"
    librarian_attempts = [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:librarian"
    ]
    assert [attempt.status for attempt in librarian_attempts] == [
        "COMPLETED",
        "COMPLETED",
    ]
    assert librarian_attempts[1].retry_of_attempt_id == librarian_attempts[0].attempt_id


def test_client_selected_panel_accepts_cross_branch_registered_parent(
    tmp_path: Path,
) -> None:
    url_lead = "https://example.test/registered-lead"
    url_child = "https://example.test/registered-child"
    quote = "Registered lead remains in the same-run source index."
    child_quote = "Child cites the other lens by its namespaced source_id."
    namespaced_lead = "source:attempt:branch:roster:librarian:1:lead"
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="cross-branch-registered-parent",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead",
                                url_lead,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("lead-claim", "lead", quote, quote)],
                    ),
                    "artifacts": [artifact("lead", url_lead, quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "child",
                                url_child,
                                parent=namespaced_lead,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim("child-claim", "child", child_quote, child_quote)
                        ],
                    ),
                    "artifacts": [artifact("child", url_child, child_quote)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert result.failed_branches == []
    child = next(item for item in result.sources if item["url"] == url_child)
    assert child["parent_source_id"] == namespaced_lead
    assert namespaced_lead in {item["source_id"] for item in result.sources}
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    graph_row = next(
        item
        for item in contract.document["source_graph"]
        if item["source_id"] == child["source_id"]
    )
    assert graph_row["parent_source_id"] == namespaced_lead


def test_client_selected_panel_rewrites_parent_when_url_node_is_popped(
    tmp_path: Path,
) -> None:
    url_lead = "https://example.test/gatk-mito"
    url_hasher = "https://example.test/gatk-hasher"
    url_child = "https://example.test/mutect2-child"
    lead_quote = "Lead page that later loses the URL node."
    hasher_quote = "Retained mitochondrial method text used as content identity."
    child_quote = "Child still points at the popped lead until rewrite."
    result, _ = _execute_three_member_panel(
        tmp_path,
        suffix="url-node-pop-parent",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source("lead", url_lead, kind="lead", access_state="proposed"),
                            source(
                                "child",
                                url_child,
                                parent="lead",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            ),
                        ],
                        claims=[
                            claim("child-claim", "child", child_quote, child_quote)
                        ],
                    ),
                    "artifacts": [artifact("child", url_child, child_quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:tracer": [
                {
                    "output": output(
                        sources=[
                            source(
                                "hasher",
                                url_hasher,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim("hasher-claim", "hasher", hasher_quote, hasher_quote)
                        ],
                    ),
                    "artifacts": [artifact("hasher", url_hasher, hasher_quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "mirror",
                                url_lead,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim("mirror-claim", "mirror", hasher_quote, hasher_quote)
                        ],
                    ),
                    "artifacts": [artifact("mirror", url_lead, hasher_quote)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert result.failed_branches == []
    popped = "source:attempt:branch:roster:librarian:1:lead"
    hasher = "source:attempt:branch:roster:tracer:1:hasher"
    assert popped not in {item["source_id"] for item in result.sources}
    assert result.source_aliases.get(popped) == hasher
    child = next(item for item in result.sources if item["url"] == url_child)
    assert child["parent_source_id"] == hasher
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    graph_row = next(
        item
        for item in contract.document["source_graph"]
        if item["source_id"] == child["source_id"]
    )
    assert graph_row["parent_source_id"] == hasher


def test_compiler_resolves_historical_dangling_parent_via_same_run_alias(
    tmp_path: Path,
) -> None:
    url_lead = "https://example.test/historical-lead"
    url_child = "https://example.test/historical-child"
    url_counter = "https://example.test/historical-counter"
    quote = "Historical lead is still registered."
    child_quote = "Historical child keeps a dangling parent until compile."
    counter = "Independent sibling stays representable."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="compiler-alias-parent",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead",
                                url_lead,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            ),
                            source(
                                "child",
                                url_child,
                                parent="lead",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            ),
                        ],
                        claims=[
                            claim("lead-claim", "lead", quote, quote),
                            claim("child-claim", "child", child_quote, child_quote),
                        ],
                    ),
                    "artifacts": [
                        artifact("lead", url_lead, quote),
                        artifact("child", url_child, child_quote),
                    ],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    url_counter, counter, source_id="counter", claim_id="counter-claim"
                )
            ],
        },
    )
    assert result.state == "COMPLETED"
    child = next(item for item in result.sources if item["url"] == url_child)
    survivor = child["parent_source_id"]
    ghost = (
        "source:attempt:branch:roster:mitochondrial_y_lineage_specialist:1:"
        "SRC--c76b351884eb9902"
    )
    child["parent_source_id"] = ghost
    result.source_aliases[ghost] = survivor
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    graph_row = next(
        item
        for item in contract.document["source_graph"]
        if item["source_id"] == child["source_id"]
    )
    assert graph_row["parent_source_id"] == survivor


def test_compiler_still_rejects_unobserved_parent_alias(tmp_path: Path) -> None:
    url_lead = "https://example.test/unobserved-lead"
    url_child = "https://example.test/unobserved-child"
    url_counter = "https://example.test/unobserved-counter"
    quote = "Lead exists before the dangling rewrite."
    child_quote = "Child parent is rewritten to an unobserved alias target."
    counter = "Sibling is independent."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="compiler-unobserved-alias",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead",
                                url_lead,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            ),
                            source(
                                "child",
                                url_child,
                                parent="lead",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            ),
                        ],
                        claims=[
                            claim("lead-claim", "lead", quote, quote),
                            claim("child-claim", "child", child_quote, child_quote),
                        ],
                    ),
                    "artifacts": [
                        artifact("lead", url_lead, quote),
                        artifact("child", url_child, child_quote),
                    ],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    url_counter, counter, source_id="counter", claim_id="counter-claim"
                )
            ],
        },
    )
    child = next(item for item in result.sources if item["url"] == url_child)
    ghost = (
        "source:attempt:branch:roster:mitochondrial_y_lineage_specialist:1:"
        "SRC--c76b351884eb9902"
    )
    child["parent_source_id"] = ghost
    result.source_aliases[ghost] = "source:never:registered"
    with pytest.raises(ContractValidationError):
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)


def test_rewrite_registered_parent_ids_nulls_alias_self_parent() -> None:
    canonical = "source:attempt:branch:roster:m4:1:source:web:zhou-pmc"
    node = {"source_id": canonical, "parent_source_id": "source:seed:13"}
    source_index = {canonical: node}
    aliases = {
        "source:seed:13": canonical,
        "source:attempt:branch:roster:m1:1:source:epmc:zhou-2022": canonical,
    }
    rewrite_registered_parent_ids([node], source_index, aliases)
    assert node["parent_source_id"] is None


def test_member_fetching_url_aliased_to_seed_does_not_create_self_parent(
    tmp_path: Path,
) -> None:
    seed_url = "https://www.mdpi.com/1660-4601/19/15/9251"
    pmc_url = "https://pmc.ncbi.nlm.nih.gov/articles/PMC9367723"
    sibling_url = "https://example.test/unrelated-sibling"
    paper = "Zhou 2022 clutter paper body used as content identity."
    sibling = "Independent sibling stays representable after the popular paper aliases."
    result, _ = _execute_three_member_panel(
        tmp_path,
        suffix="alias-seed-self-parent",
        payload=request(mode="AUTO", seed_urls=[seed_url]),
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "zhou-pmc",
                                pmc_url,
                                parent="source:seed:1",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("pmc-claim", "zhou-pmc", paper, paper)],
                    ),
                    "artifacts": [artifact("zhou-pmc", pmc_url, paper)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:tracer": [
                {
                    "output": output(
                        sources=[
                            source(
                                "zhou-mdpi",
                                seed_url,
                                parent="source:seed:1",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("mdpi-claim", "zhou-mdpi", paper, paper)],
                    ),
                    "artifacts": [artifact("zhou-mdpi", seed_url, paper)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "sibling",
                                sibling_url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("sibling-claim", "sibling", sibling, sibling)],
                    ),
                    "artifacts": [artifact("sibling", sibling_url, sibling)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "SOURCE_GRAPH_CYCLE" for row in result.failed_branches
    )
    for item in result.sources:
        assert item.get("parent_source_id") != item["source_id"]
    canonical = next(item for item in result.sources if item.get("url") == pmc_url)
    assert canonical["parent_source_id"] is None
    assert result.source_aliases.get("source:seed:1") == canonical["source_id"]
    assert any(item.get("url") == sibling_url for item in result.sources)
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    graph_row = next(
        item
        for item in contract.document["source_graph"]
        if item["source_id"] == canonical["source_id"]
    )
    assert graph_row["parent_source_id"] is None
    assert any(item["text"] == sibling for item in contract.document["claims"])


def test_injected_self_parent_fails_only_its_branch_and_emits_sibling_contract(
    tmp_path: Path,
) -> None:
    librarian_url = "https://example.test/librarian-paper"
    sibling_url = "https://example.test/red-team-paper"
    librarian_quote = "Librarian retrieved the official policy."
    sibling_quote = "Adversarial check retrieved an independent counter-source."
    result, _ = _execute_three_member_panel(
        tmp_path,
        suffix="injected-self-parent-cycle",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "lead",
                                librarian_url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim(
                                "librarian-claim",
                                "lead",
                                librarian_quote,
                                librarian_quote,
                            )
                        ],
                    ),
                    "artifacts": [artifact("lead", librarian_url, librarian_quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:tracer": [
                {
                    "output": output(
                        sources=[
                            source(
                                "loop",
                                "https://example.test/self-parent",
                                parent="loop",
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim(
                                "loop-claim",
                                "loop",
                                "Cyclic node cites itself as parent.",
                                "Cyclic node cites itself as parent.",
                            )
                        ],
                    ),
                    "artifacts": [
                        artifact(
                            "loop",
                            "https://example.test/self-parent",
                            "Cyclic node cites itself as parent.",
                        )
                    ],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                {
                    "output": output(
                        sources=[
                            source(
                                "sibling",
                                sibling_url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[
                            claim(
                                "sibling-claim",
                                "sibling",
                                sibling_quote,
                                sibling_quote,
                            )
                        ],
                    ),
                    "artifacts": [artifact("sibling", sibling_url, sibling_quote)],
                    "num_turns": 2,
                }
            ],
        },
    )

    assert result.state == "COMPLETED"
    cycle_failures = [
        row
        for row in result.failed_branches
        if row.get("code") == "SOURCE_GRAPH_CYCLE"
    ]
    assert [row["branch_id"] for row in cycle_failures] == ["branch:roster:tracer"]
    assert not any(
        item.get("url") == "https://example.test/self-parent" for item in result.sources
    )
    assert any(item.get("url") == librarian_url for item in result.sources)
    assert any(item.get("url") == sibling_url for item in result.sources)
    subset, _omitted = client_selected_representable_result(result)
    assert subset is not None
    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    texts = {item["text"] for item in contract.document["claims"]}
    assert librarian_quote in texts
    assert sibling_quote in texts
    assert "Cyclic node cites itself as parent." not in texts


def test_client_selected_catalog_survives_claim_parent_missing(tmp_path: Path) -> None:
    librarian = candidate_profile(
        profile_id="fixture-librarian-claim-parent",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-claim-parent",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-claim-parent-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that a missing claim parent does not abort the catalog.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    orphan = claim("child", "lead-1", "Child finding without its parent claim.", None)
    orphan["parent_claim_id"] = "ghost-parent"
    provider = ScriptedProvider(
        [
            output(claims=[orphan]),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/sibling",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    catalog = Catalog(tmp_path)
    panel_request = request(mode="AUTO")
    run = catalog.start_run(panel_request, "owner", "client", "claim-parent")

    def profile_selection_sink(
        run_id: str,
        branch_id: str,
        attempt_id: str,
        snapshot: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        return dict(
            catalog.archive_profile_selection(
                run_id,
                branch_id,
                attempt_id,
                snapshot,
                reason,
                "owner",
                "client",
            )
        )

    result = ResearchController(
        provider,
        profile_selection_sink=profile_selection_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        checkpoint_sink=lambda value: catalog.save_controller_checkpoint(
            run.run_id,
            value,
            owner_id="owner",
            client_id="client",
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(panel_request, run.run_id, roster=roster)

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "CLAIM_PARENT_MISSING" for row in result.failed_branches
    )
    child_row = next(
        item
        for item in result.claims
        if "Child finding without its parent claim." in str(item.get("text") or "")
    )
    assert child_row["parent_claim_id"] is None
    assert any("CLAIM_PARENT_MISSING" in warning for warning in result.warnings)
    assert any(source["url"] == "https://example.com/sibling" for source in result.sources)
    persisted = catalog.list_attempts(run.run_id)
    assert {str(item.status) for item in persisted} == {"COMPLETED"}


def test_client_selected_panel_completes_with_followup_notes() -> None:
    librarian = candidate_profile(
        profile_id="fixture-librarian-notes",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-notes",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-two-member-notes-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that a panel finishes instead of waiting.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "blocked",
                        "https://example.test/blocked",
                        access_state="inaccessible",
                    )
                ],
                coverage=[
                    {
                        "item_id": "blocked",
                        "state": "inaccessible",
                        "reason": "paywall requires institutional login",
                    }
                ],
                gaps=[
                    {
                        "gap_id": "country",
                        "claim_id": None,
                        "source_ids": ["blocked"],
                        "cause": "Owner country is unknown.",
                        "exact_action": "Does the owner live in Germany?",
                        "decision_change": "Could change which tax works to add.",
                        "actionable": True,
                    }
                ],
            ),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/counter",
                        kind="contradictory",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode="AUTO"), "run-client-selected-notes", roster=roster)

    assert result.state == "COMPLETED"
    assert result.followups
    assert result.followups[0]["exact_action"] == "Does the owner live in Germany?"
    assert result.pending_input_requests == []
    assert all(branch.status != "WAITING_FOR_INPUT" for branch in result.branches)
    assert result.stop_reason == (
        "Novel actionable gaps remain and are preserved as FOLLOWUP_REQUIRED."
    )
    assert any("did not wait for owner input" in warning for warning in result.warnings)


def test_client_selected_single_member_finishes_with_notes() -> None:
    principal = candidate_profile(
        profile_id="fixture-single-notes",
        capability="DISCOVERY",
    )
    roster = build_roster(
        roster_id="offline-single-notes",
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(principal, member_id="principal")],
        selection_reason="Offline proof that a one-member roster still delivers the report.",
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "blocked",
                        "https://example.test/blocked",
                        access_state="inaccessible",
                    )
                ],
                coverage=[
                    {
                        "item_id": "blocked",
                        "state": "inaccessible",
                        "reason": "paywall requires institutional login",
                    }
                ],
                gaps=[
                    {
                        "gap_id": "access",
                        "claim_id": None,
                        "source_ids": ["blocked"],
                        "cause": "403 from source host",
                        "exact_action": "Provide authorized access to the named source URL.",
                        "decision_change": "Primary material could change UNKNOWN.",
                        "actionable": True,
                    }
                ],
            )
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(principal["profile_id"], principal["version"]): principal}
        ),
    ).execute(request(mode="AUTO"), "run-client-selected-single-notes", roster=roster)

    assert result.state == "BLOCKED"
    assert result.error is not None
    assert result.error["code"] == "ROSTER_DELIVERY_EMPTY"
    assert result.pending_input_requests == []
    assert all(branch.status != "WAITING_FOR_INPUT" for branch in result.branches)
    assert any("did not wait for owner input" in warning for warning in result.warnings)
    assert result.followups
    assert result.followups[0]["exact_action"] == (
        "Provide authorized access to the named source URL."
    )


def test_client_selected_batches_runs_homogeneous_wave() -> None:
    tracer = candidate_profile(
        profile_id="fixture-batches-tracer",
        capability="DISCOVERY",
    )
    roster = build_roster(
        roster_id="offline-two-lane-batches",
        topology="BATCHES",
        selecting_client={"client_kind": "CURSOR", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(tracer, member_id="x-posts"),
            _member_from_snapshot(tracer, member_id="official-docs"),
        ],
        selection_reason="Offline proof that BATCHES is two lanes of one profile.",
    )
    barrier = threading.Barrier(2, timeout=5)

    def worker(invocation: Any) -> dict[str, Any]:
        if invocation.branch["branch_id"] == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(summary="Lots synthesized.")
        barrier.wait()
        return output(
            sources=[
                source(
                    f"lead-{invocation.branch['branch_id']}",
                    "https://example.com/batch",
                    kind="material",
                    authority="primary_repository",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ]
        )

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(tracer["profile_id"], tracer["version"]): tracer}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), "run-client-selected-batches", roster=roster)

    assert result.state == "COMPLETED"
    assert result.executed_topology == "BATCHES"
    assert result.route_mode == "BATCHES"
    assert len(provider.invocations) == 3
    lot_attempts = [
        item
        for item in result.attempts
        if item.branch_id
        not in {ROSTER_ROOT_BRANCH_ID, BATCHES_SYNTHESIS_BRANCH_ID}
    ]
    assert len(lot_attempts) == 2
    assert all(item.topology_mode == "BATCHES" for item in lot_attempts)
    assert all(item.role == "professional" for item in lot_attempts)
    synthesis = next(
        item
        for item in result.attempts
        if item.branch_id == BATCHES_SYNTHESIS_BRANCH_ID
    )
    assert synthesis.role == "synthesis"
    started = sorted(item.started_at for item in lot_attempts)
    finished = sorted(item.finished_at for item in lot_attempts)
    assert started[0] <= started[1] <= finished[0]


def test_report_prints_followups_as_end_notes_not_a_gate() -> None:
    from research_swarm.service import ResearchService

    section = ResearchService._followup_notes_section(
        {
            "followups": [
                {
                    "state": "requested",
                    "exact_action": "Does the owner live in Germany?",
                    "gap": "country unknown",
                }
            ]
        }
    )
    assert "Notes for a later run" in section
    assert "did not pause the run" in section
    assert "Does the owner live in Germany?" in section
    assert ResearchService._followup_notes_section({}) == ""
    assert (
        ResearchService._followup_notes_section(
            {"followups": [{"state": "resolved", "exact_action": "done"}]}
        )
        == ""
    )


def test_inconsistent_semantic_relation_is_demoted_not_fatal() -> None:
    from research_swarm.provider import WorkerOutput

    payload = output(
        claims=[
            {
                "claim_id": "c1",
                "parent_claim_id": None,
                "text": "A contradictory claim.",
                "claim_type": "material",
                "source_id": None,
                "relation": "contradicts",
                "quote": None,
                "locator": None,
                "temporal_state": "current_snapshot",
                "exact_gap": None,
                "actionable_gap": False,
                "source_says": None,
                "evidence_supports": False,
                "semantic_rationale": "Model labeled contradicts without support flag.",
                "limitation_scope": None,
            }
        ]
    )
    parsed = WorkerOutput.from_mapping(payload)
    assert parsed.claims[0]["relation"] == "insufficient"
    assert parsed.claims[0]["evidence_supports"] is None
    assert "demoted inconsistent" in str(parsed.claims[0]["exact_gap"]).lower()


def _seal_controller_result(tmp_path: Path, result: Any) -> tuple[Any, str, dict[str, Any]]:
    from research_swarm.catalog import Catalog
    from research_swarm.service import ResearchService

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
    return terminal, report, receipt


def test_client_selected_panel_report_survives_unbound_claim(tmp_path: Path) -> None:
    from research_swarm.contracts.compiler import CompilationError, compile_shared_contract

    librarian = candidate_profile(
        profile_id="fixture-librarian-unbound",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-unbound",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-unbound-claim-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Offline proof that an unbound packet does not trash the report.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "lead-1",
                        "https://example.com/sibling-paper",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                claims=[
                    claim(
                        "sibling",
                        "lead-1",
                        "Sibling paper remains worth adding.",
                        None,
                    )
                ],
            ),
            output(
                claims=[
                    claim(
                        "gap",
                        None,
                        "Owner country is unknown.",
                        None,
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode="AUTO"), "run-client-selected-unbound", roster=roster)

    assert result.state == "COMPLETED"
    assert any(item.get("source_id") is None for item in result.evidence)
    assert any(
        "Sibling paper remains worth adding." == claim_row["text"]
        for claim_row in result.claims
    )
    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "COMPLETED"
    assert receipt["state"] == "COMPLETED"
    assert receipt["contract_emitted"] is False
    assert "State: `FAILED`" not in report
    assert "Sibling paper remains worth adding." in report
    assert "Findings from the ledger" in report
    sealed = terminal.result if isinstance(terminal.result, dict) else {}
    assert any(
        "Frozen contract not emitted" in str(warning)
        for warning in (sealed.get("warnings") or [])
    )


def test_unbound_claim_still_fails_closed_without_roster(tmp_path: Path) -> None:
    result = ResearchController(
        ScriptedProvider(
            [
                output(
                    sources=[
                        source(
                            "lead",
                            "https://example.com/policy",
                            kind="material",
                            authority="primary_repository",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[
                        claim(
                            "bound",
                            "lead",
                            "Sibling paper remains worth adding.",
                            None,
                        ),
                        claim("gap", None, "Owner country is unknown.", None),
                    ],
                )
            ]
        )
    ).execute(request(), "run-unbound-without-roster")
    assert result.state == "COMPLETED"
    assert result.selection_mode == "LEGACY_DYNAMIC"
    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "FAILED"
    assert receipt["state"] == "FAILED"
    assert receipt["contract_emitted"] is False
    assert "UNBOUND_CLAIM_NOT_REPRESENTABLE" in report


def test_client_selected_representable_result_excludes_empty_completed_attempt(
    tmp_path: Path,
) -> None:
    librarian = candidate_profile(
        profile_id="fixture-librarian-empty-attempt",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-empty-attempt",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-empty-completed-attempt",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Empty COMPLETED sibling must not abort the frozen stamp.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    url = "https://example.com/official-empty-attempt-policy"
    quote = "The official policy names the current pipeline architecture."
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "official",
                                url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("policy", "official", quote, quote)],
                    ),
                    "artifacts": [artifact("official", url, quote)],
                },
                output(),
            ]
        ),
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), "run-client-selected-empty-attempt", roster=roster)

    empty_attempts = [
        attempt
        for attempt in result.attempts
        if attempt.status == "COMPLETED"
        and not (result.attempt_outputs.get(attempt.attempt_id) or {}).get("sources")
    ]
    assert len(empty_attempts) == 1
    empty_id = empty_attempts[0].attempt_id
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    assert len(contract.document["audit"]["adapters"]) == 1
    assert (
        contract.document["audit"]["adapters"][0]["transform_version"]
        == "dynamic-compiler-v1"
    )

    subset, _omitted = client_selected_representable_result(result)
    assert subset is not None
    assert all(attempt.attempt_id != empty_id for attempt in subset.attempts)
    assert empty_id not in subset.attempt_outputs
    subset_contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert subset_contract.receipt["ok"] is True
    adapter_tasks = [
        row.get("task_id")
        for row in subset_contract.document["audit"]["adapters"]
        if isinstance(row, dict)
    ]
    assert f"adapter-task:{empty_id}" not in adapter_tasks


def _red_team_attempts(result: Any) -> list[Any]:
    return [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:red-team"
    ]


def _red_team_invocations(provider: ScriptedProvider) -> list[ProviderInvocation]:
    return [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:red-team"
    ]


@pytest.mark.parametrize("hollow_stop", ["in_progress", "tooling"])
def test_client_selected_initial_phase_empty_is_failed_not_stopped(
    tmp_path: Path,
    hollow_stop: str,
) -> None:
    url = f"https://example.com/hollow-{hollow_stop}-policy"
    quote = "The official policy names the current pipeline architecture."
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix=f"hollow-{hollow_stop}",
        script={
            "branch:roster:librarian": [_librarian_envelope(url, quote)],
            "branch:roster:red-team": [
                _hollow_envelope(hollow_stop),
                _hollow_envelope(hollow_stop),
                _hollow_envelope(hollow_stop),
                _hollow_envelope(hollow_stop),
                _hollow_envelope(hollow_stop),
            ],
        },
    )

    assert result.state == "COMPLETED"
    librarian_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:librarian"
    )
    hollow_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert librarian_branch.status == "MERGED"
    assert hollow_branch.status == "BLOCKED"
    hollow_attempts = _red_team_attempts(result)
    assert len(hollow_attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in hollow_attempts)
    assert [(attempt.outcome or {}).get("code") for attempt in hollow_attempts] == [
        "INITIAL_PHASE_EMPTY"
    ] * 5
    for earlier, later in zip(hollow_attempts, hollow_attempts[1:]):
        assert later.retry_of_attempt_id == earlier.attempt_id
    assert hollow_attempts[1].session_id == hollow_attempts[0].session_id
    assert all(
        item.session_id != hollow_attempts[0].session_id for item in hollow_attempts[2:]
    )
    librarian_attempt = next(
        attempt
        for attempt in result.attempts
        if attempt.branch_id == librarian_branch.branch_id
    )
    assert librarian_attempt.status == "COMPLETED"
    assert any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    assert any(
        "CLIENT_SELECTED member(s) failed" in warning for warning in result.warnings
    )
    red_invocations = _red_team_invocations(provider)
    assert len(red_invocations) == 5
    assert red_invocations[0].incomplete_retry is False
    assert red_invocations[0].resume is False
    assert red_invocations[1].incomplete_retry is True
    assert red_invocations[1].resume is True
    assert red_invocations[1].session_id == red_invocations[0].session_id
    assert str(red_invocations[1].retry_instruction or "").startswith(
        "Your first action is a WebSearch tool call"
    )
    for later in red_invocations[2:]:
        assert later.incomplete_retry is True
        assert later.resume is False
        assert later.session_id != red_invocations[0].session_id
        assert str(later.retry_instruction or "").startswith("Open a new session.")
    assert "lost_member_reassigned_to" not in result.telemetry


def test_client_selected_incomplete_retry_then_tools_merges(
    tmp_path: Path,
) -> None:
    librarian_url = "https://example.com/retry-lib-policy"
    retry_url = "https://example.com/retry-red-policy"
    quote = "The official policy names the current pipeline architecture."
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="retry-then-tools",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(librarian_url, quote, source_id="lib-lead")
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _librarian_envelope(
                    retry_url,
                    quote,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "MERGED"
    assert not any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    red_attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in red_attempts] == ["FAILED", "COMPLETED"]
    assert red_attempts[1].retry_of_attempt_id == red_attempts[0].attempt_id
    red_invocations = _red_team_invocations(provider)
    assert red_invocations[0].incomplete_retry is False
    assert red_invocations[1].incomplete_retry is True
    _terminal, report, _receipt = _seal_controller_result(tmp_path, result)
    assert "## Sources from the ledger" in report
    assert librarian_url in report
    assert retry_url in report


def test_client_selected_empty_end_turn_retries_same_native_session(
    tmp_path: Path,
) -> None:
    librarian_url = "https://example.com/end-turn-lib-policy"
    retry_url = "https://example.com/end-turn-red-policy"
    quote = "The official policy names the current pipeline architecture."
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="empty-end-turn-resume",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(librarian_url, quote, source_id="lib-lead")
            ],
            "branch:roster:red-team": [
                _hollow_end_turn_envelope(),
                _librarian_envelope(
                    retry_url,
                    quote,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "MERGED"
    assert not any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    red_attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in red_attempts] == ["FAILED", "COMPLETED"]
    assert red_attempts[0].attempt_id != red_attempts[1].attempt_id
    assert red_attempts[1].retry_of_attempt_id == red_attempts[0].attempt_id
    assert red_attempts[1].session_id == red_attempts[0].session_id
    assert red_attempts[0].receipt is not None
    assert red_attempts[0].receipt["attempt_id"] == red_attempts[0].attempt_id
    assert list(red_attempts[0].receipt.get("cli_stop_reasons") or []) == ["end_turn"]
    assert (red_attempts[0].receipt.get("tool_names") or []) == []
    red_invocations = _red_team_invocations(provider)
    assert len(red_invocations) == 2
    assert red_invocations[0].resume is False
    assert red_invocations[1].resume is True
    assert red_invocations[1].session_id == red_invocations[0].session_id
    assert red_invocations[1].incomplete_retry is True
    assert red_invocations[1].contract_retry_code == "INITIAL_PHASE_EMPTY"
    assert red_invocations[1].tool_contract == red_invocations[0].tool_contract
    assert red_invocations[1].allowed_native_tools == red_invocations[0].allowed_native_tools
    librarian_session = next(
        invocation.session_id
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:librarian"
    )
    assert librarian_session != red_invocations[0].session_id
    counted = result.telemetry.get("budget_counted_attempt_ids") or []
    assert red_attempts[0].attempt_id in counted
    assert red_attempts[1].attempt_id in counted


def test_client_selected_empty_end_turn_twice_stays_blocked(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="empty-end-turn-blocked",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/end-turn-block-lib",
                    "The official policy names the current pipeline architecture.",
                )
            ],
            "branch:roster:red-team": [
                _hollow_end_turn_envelope("placeholder"),
                _hollow_end_turn_envelope("tooling"),
                _hollow_end_turn_envelope("in_progress"),
                _hollow_end_turn_envelope("in_progress"),
                _hollow_end_turn_envelope("in_progress"),
            ],
        },
    )

    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "BLOCKED"
    assert any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    red_attempts = _red_team_attempts(result)
    assert len(red_attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in red_attempts)
    assert [(attempt.outcome or {}).get("code") for attempt in red_attempts] == [
        "INITIAL_PHASE_EMPTY"
    ] * 5
    assert red_attempts[1].session_id == red_attempts[0].session_id
    assert red_attempts[2].session_id != red_attempts[0].session_id
    assert red_attempts[0].attempt_id != red_attempts[1].attempt_id
    red_invocations = _red_team_invocations(provider)
    assert len(red_invocations) == 5
    assert red_invocations[1].resume is True
    assert red_invocations[1].session_id == red_invocations[0].session_id
    assert all(item.resume is False for item in red_invocations[2:])
    assert all(
        item.session_id != red_invocations[0].session_id for item in red_invocations[2:]
    )
    assert str(red_invocations[1].retry_instruction or "").startswith(
        "Your first action is a WebSearch tool call"
    )
    assert str(red_invocations[2].retry_instruction or "").startswith(
        "Open a new session."
    )
    assert "lost_member_reassigned_to" not in result.telemetry
    first_receipt_ids = [
        row["attempt_id"]
        for row in result.provider_receipts
        if row.get("attempt_id") == red_attempts[0].attempt_id
    ]
    assert first_receipt_ids == [red_attempts[0].attempt_id]


def test_client_selected_hollow_without_end_turn_resumes_through_the_cap(
    tmp_path: Path,
) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="hollow-no-cli-stop",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/hollow-fresh-lib",
                    "The official policy names the current pipeline architecture.",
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

    red_invocations = _red_team_invocations(provider)
    assert len(red_invocations) == 5
    assert red_invocations[1].resume is True
    assert red_invocations[1].session_id == red_invocations[0].session_id
    assert all(item.resume is False for item in red_invocations[2:])
    assert all(
        item.session_id != red_invocations[0].session_id for item in red_invocations[2:]
    )
    assert all(item.incomplete_retry is True for item in red_invocations[1:])
    assert str(red_invocations[1].retry_instruction or "").startswith(
        "Your first action is a WebSearch tool call"
    )
    assert str(red_invocations[2].retry_instruction or "").startswith(
        "Open a new session."
    )
    assert "lost_member_reassigned_to" not in result.telemetry
    assert result.state == "COMPLETED"


def _merge_journal_signature(result: Any) -> list[tuple[str, str | None, str | None]]:
    """Deterministic merge/journal order: send order, not wall clock."""

    rows: list[tuple[str, str | None, str | None]] = []
    for event in result.journal_events:
        event_type = str(event.get("event_type"))
        payload = event.get("payload") or {}
        if event_type == "branch_merged":
            rows.append(
                (
                    event_type,
                    str(payload.get("branch_id")),
                    str(payload.get("attempt_id")),
                )
            )
        elif event_type == "ledger_revised":
            rows.append(
                (
                    event_type,
                    str(payload.get("claim_id")),
                    str(payload.get("disposition")),
                )
            )
    return rows


def test_client_selected_contract_retry_is_planned_before_slow_sibling_completes(
    tmp_path: Path,
) -> None:
    """A hollow lens is re-planned into the same wave; merge order stays send order.

    The slow sibling blocks inside the provider until the tracer retry has been
    *planned* (its invoke starts, which is after attempt_planned). Today's
    `_invoke_wave` barrier waits for every future before any retry is planned,
    so this assertion fails: attempt_planned of the retry is after
    attempt_completed of the slow sibling.
    """

    def _run(run_id: str) -> Any:
        retry_planned = threading.Event()

        def script(invocation: ProviderInvocation) -> Any:
            branch_id = invocation.branch["branch_id"]
            if branch_id == "branch:roster:red-team":
                if not retry_planned.wait(timeout=2):
                    raise AssertionError(
                        "slow sibling released before the tracer retry was planned"
                    )
                return _librarian_envelope(
                    "https://example.com/slow-sibling-policy",
                    "Slow sibling finished after the hollow retry was already planned.",
                    source_id="slow",
                    claim_id="slow-policy",
                )
            if branch_id == "branch:roster:tracer":
                if invocation.incomplete_retry:
                    retry_planned.set()
                    return _librarian_envelope(
                        "https://example.com/tracer-retry-policy",
                        "Tracer recovered on the intra-wave retry.",
                        source_id="tracer-retry",
                        claim_id="tracer-retry-policy",
                    )
                return _hollow_envelope("in_progress")
            return _librarian_envelope(
                "https://example.com/librarian-policy",
                "Librarian finished a complete title.",
                source_id="lib",
                claim_id="lib-policy",
            )

        result, provider = _execute_three_member_panel(
            tmp_path / run_id,
            suffix=f"intra-wave-{run_id}",
            script=script,
            run_id=run_id,
        )
        assert retry_planned.is_set()
        tracer_invocations = [
            invocation
            for invocation in provider.invocations
            if invocation.branch["branch_id"] == "branch:roster:tracer"
        ]
        assert len(tracer_invocations) == 2
        assert tracer_invocations[0].incomplete_retry is False
        assert tracer_invocations[1].incomplete_retry is True
        return result

    first = _run("run-intra-wave-a")
    second = _run("run-intra-wave-b")

    events = first.journal_events
    retry_planned_index = next(
        index
        for index, event in enumerate(events)
        if event["event_type"] == "attempt_planned"
        and event["payload"].get("branch_id") == "branch:roster:tracer"
        and event["payload"].get("retry_of_attempt_id")
    )
    slow_completed_index = next(
        index
        for index, event in enumerate(events)
        if event["event_type"] == "attempt_completed"
        and event["payload"].get("branch_id") == "branch:roster:red-team"
    )
    assert retry_planned_index < slow_completed_index

    assert _merge_journal_signature(first) == _merge_journal_signature(second)
    first_texts = sorted(str(claim["text"]) for claim in first.claims)
    second_texts = sorted(str(claim["text"]) for claim in second.claims)
    assert first_texts == second_texts
    assert "Librarian finished a complete title." in first_texts
    assert "Tracer recovered on the intra-wave retry." in first_texts
    assert (
        "Slow sibling finished after the hollow retry was already planned."
        in first_texts
    )
    tracer = next(
        branch
        for branch in first.branches
        if branch.branch_id == "branch:roster:tracer"
    )
    assert tracer.status == "MERGED"
    tracer_attempts = [
        attempt
        for attempt in first.attempts
        if attempt.branch_id == "branch:roster:tracer"
    ]
    assert [attempt.status for attempt in tracer_attempts] == ["FAILED", "COMPLETED"]
    assert tracer_attempts[1].retry_of_attempt_id == tracer_attempts[0].attempt_id


def test_run_receipt_counts_initial_phase_empty_by_profile_id(
    tmp_path: Path,
) -> None:
    quote = "The official policy names the current pipeline architecture."
    blocked, _provider = _execute_two_member_panel(
        tmp_path / "blocked",
        suffix="receipt-empty-blocked",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/receipt-empty-lib",
                    quote,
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
    recovered, _ = _execute_two_member_panel(
        tmp_path / "recovered",
        suffix="receipt-empty-recovered",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/receipt-empty-lib-ok",
                    quote,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _librarian_envelope(
                    "https://example.com/receipt-empty-red-ok",
                    quote,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    def _profile_id(result: Any, branch_id: str) -> str:
        attempt = next(
            item
            for item in result.attempts
            if item.branch_id == branch_id and item.profile_ref
        )
        return str(attempt.profile_ref["profile_id"])

    _terminal, _report, blocked_receipt = _seal_controller_result(
        tmp_path / "seal-blocked", blocked
    )
    blocked_red = _profile_id(blocked, "branch:roster:red-team")
    blocked_lib = _profile_id(blocked, "branch:roster:librarian")
    blocked_counts = blocked_receipt["initial_phase_empty_by_profile_id"]
    assert blocked_counts == {blocked_red: 5}
    assert blocked_lib not in blocked_counts

    _terminal, _report, recovered_receipt = _seal_controller_result(
        tmp_path / "seal-recovered", recovered
    )
    recovered_red = _profile_id(recovered, "branch:roster:red-team")
    recovered_lib = _profile_id(recovered, "branch:roster:librarian")
    recovered_counts = recovered_receipt["initial_phase_empty_by_profile_id"]
    assert recovered_counts == {recovered_red: 1}
    assert recovered_lib not in recovered_counts


def test_client_selected_retry_prompt_contains_next_possible_step(
    tmp_path: Path,
) -> None:
    from research_swarm.provider import _build_prompt

    quote = "The official policy names the current pipeline architecture."
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="retry-instruction",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/retry-instruction-lib",
                    quote,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _librarian_envelope(
                    "https://example.com/retry-instruction-red",
                    quote,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    assert result.state == "COMPLETED"
    retry = next(
        invocation
        for invocation in _red_team_invocations(provider)
        if invocation.incomplete_retry
    )
    assert retry.retry_instruction is not None
    assert retry.retry_instruction.startswith(
        "Your first action is a WebSearch tool call"
    )
    prompt = _build_prompt(retry)
    assert retry.retry_instruction in prompt
    assert "stopped without using tools" not in prompt


def test_client_selected_incomplete_retry_does_not_pending_a_running_branch_under_catalog(
    tmp_path: Path,
) -> None:
    librarian_url = "https://example.com/catalog-retry-lib-policy"
    retry_url = "https://example.com/catalog-retry-red-policy"
    quote = "The official policy names the current pipeline architecture."
    result, provider, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path,
        suffix="catalog-retry-running",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(librarian_url, quote, source_id="lib-lead")
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _librarian_envelope(
                    retry_url,
                    quote,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    assert result.state == "COMPLETED"
    librarian = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:librarian"
    )
    red = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert librarian.status == "MERGED"
    assert red.status == "MERGED"
    persisted_status = {
        item.branch_id: str(item.status) for item in catalog.list_branches(run_id)
    }
    assert persisted_status["branch:roster:librarian"] == "MERGED"
    assert persisted_status["branch:roster:red-team"] == "MERGED"
    assert "PENDING" not in persisted_status.values()
    red_attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in red_attempts] == ["FAILED", "COMPLETED"]
    persisted_red = [
        item
        for item in catalog.list_attempts(run_id)
        if item.branch_id == "branch:roster:red-team"
    ]
    assert [str(item.status) for item in persisted_red] == ["FAILED", "COMPLETED"]
    red_invocations = _red_team_invocations(provider)
    assert red_invocations[0].incomplete_retry is False
    assert red_invocations[1].incomplete_retry is True


def test_client_selected_catalog_error_on_one_member_does_not_abort_siblings(
    tmp_path: Path,
) -> None:
    librarian_url = "https://example.com/catalog-isolate-lib-policy"
    quote = "The official policy names the current pipeline architecture."
    poisoned = {"fired": False}

    def wrap_checkpoint(
        payload: dict[str, Any],
        persist: Callable[[Mapping[str, Any]], None],
    ) -> None:
        attempts = [
            item
            for item in payload.get("attempts") or []
            if isinstance(item, Mapping)
        ]
        librarian_completed = any(
            item.get("branch_id") == "branch:roster:librarian"
            and item.get("status") == "COMPLETED"
            for item in attempts
        )
        red_empty = any(
            item.get("branch_id") == "branch:roster:red-team"
            and item.get("status") == "FAILED"
            and (item.get("outcome") or {}).get("code") == "INITIAL_PHASE_EMPTY"
            for item in attempts
        )
        if librarian_completed and red_empty and not poisoned["fired"]:
            poisoned["fired"] = True
            raise CatalogError(
                "injected catalog failure after sibling COMPLETED"
            )
        persist(payload)

    result, _provider, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path,
        suffix="catalog-isolate-checkpoint",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(librarian_url, quote, source_id="lib-lead")
            ],
            "branch:roster:red-team": [_hollow_envelope("in_progress")],
        },
        wrap_checkpoint=wrap_checkpoint,
    )

    assert poisoned["fired"] is True
    assert result.state == "COMPLETED"
    librarian = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:librarian"
    )
    red = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert librarian.status == "MERGED"
    assert red.status == "BLOCKED"
    persisted_status = {
        item.branch_id: str(item.status) for item in catalog.list_branches(run_id)
    }
    assert persisted_status["branch:roster:librarian"] == "MERGED"
    assert persisted_status["branch:roster:red-team"] == "BLOCKED"
    assert any(
        "CLIENT_SELECTED member(s) failed" in warning for warning in result.warnings
    )


def test_client_selected_in_progress_with_fabricated_claims_is_not_completed(
    tmp_path: Path,
) -> None:
    url = "https://example.com/fabricated-policy"
    quote = "Invented without tools."
    fabricated = {
        "output": output(
            stop_reason="in_progress",
            sources=[
                source(
                    "fabricated",
                    url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim("fabricated-policy", "fabricated", quote, quote)],
        )
    }
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="fabricated-in-progress",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/fabricated-lib-policy",
                    "The official policy names the current pipeline architecture.",
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [fabricated for _ in range(5)],
        },
    )
    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "BLOCKED"
    red_attempts = _red_team_attempts(result)
    assert len(red_attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in red_attempts)
    assert [(attempt.outcome or {}).get("code") for attempt in red_attempts] == [
        "INITIAL_PHASE_EMPTY"
    ] * 5
    assert red_attempts[1].session_id == red_attempts[0].session_id
    assert red_attempts[2].session_id != red_attempts[0].session_id
    assert not any(
        attempt.status == "COMPLETED" for attempt in red_attempts
    )


def test_client_selected_genuine_empty_search_is_completed_absence(
    tmp_path: Path,
) -> None:
    """A gap is the explicit nothing-to-report. A bare empty payload is #240."""

    genuine_empty = {
        "output": output(
            stop_reason="No novel useful next action remains.",
            gaps=[
                {
                    "gap_id": "nothing-open",
                    "claim_id": None,
                    "source_ids": [],
                    "cause": "Open sources do not contain a citable page for this question.",
                    "exact_action": "Record the open-source search as empty and do not invent a source.",
                    "decision_change": "The panel can seal without a citation from this lens.",
                    "actionable": True,
                }
            ],
        ),
        "tool_names": ["WebSearch"],
        "num_turns": 2,
    }
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="genuine-empty",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/genuine-empty-lib",
                    "The official policy names the current pipeline architecture.",
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [genuine_empty],
        },
    )
    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "STOPPED"
    red_attempts = _red_team_attempts(result)
    assert len(red_attempts) == 1
    assert red_attempts[0].status == "COMPLETED"
    assert not any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    assert any(
        row.get("claim_text") == "This lens used tools and found no sources."
        for row in result.absence_ledger
    )


def test_client_selected_in_progress_after_tools_is_not_a_finished_title(
    tmp_path: Path,
) -> None:
    plan = {
        "output": output(stop_reason="in_progress"),
        "tool_names": ["WebSearch"],
        "num_turns": 2,
    }
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="plan-after-tools",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/plan-after-tools-lib",
                    "The official policy names the current pipeline architecture.",
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [plan for _ in range(5)],
        },
    )
    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "BLOCKED"
    red_attempts = _red_team_attempts(result)
    assert len(red_attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in red_attempts)
    assert [(attempt.outcome or {}).get("code") for attempt in red_attempts] == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]


def test_client_selected_one_turn_zero_tools_is_not_a_finished_title(
    tmp_path: Path,
) -> None:
    one_turn = {"output": output(), "num_turns": 1}
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="one-turn-no-tools",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/one-turn-lib",
                    "The official policy names the current pipeline architecture.",
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [one_turn for _ in range(5)],
        },
    )
    red_branch = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )
    assert red_branch.status == "BLOCKED"
    red_attempts = _red_team_attempts(result)
    assert len(red_attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in red_attempts)
    assert [(attempt.outcome or {}).get("code") for attempt in red_attempts] == [
        "INITIAL_PHASE_EMPTY"
    ] * 5
    assert red_attempts[1].session_id == red_attempts[0].session_id
    assert red_attempts[2].session_id != red_attempts[0].session_id


def test_ledger_findings_one_canonical_per_question_preserves_dissent() -> None:
    disagree = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:q01-keep",
                    "text": "Q1 KEEP the current storage stack.",
                    "owner_branch_id": "branch:roster:keep_current_minimal_systems",
                },
                {
                    "claim_id": "claim:q01-stop",
                    "text": "Q01 STOP the current storage stack.",
                    "owner_branch_id": "branch:roster:adversarial_architecture_skeptic",
                },
            ],
            "ledger_revisions": [
                {"claim_id": "claim:q01-keep", "disposition": "adopt"},
                {"claim_id": "claim:q01-stop", "disposition": "adopt"},
            ],
            "evidence": [],
            "followups": [
                {
                    "claim_id": "claim:q01-stop",
                    "state": "requested",
                    "exact_action": "Name the replacement before stopping.",
                }
            ],
        }
    )
    assert "## Findings from the ledger" in disagree
    assert disagree.count("- Canonical `Q01`") == 1
    assert "lenses disagree: STOP vs KEEP" in disagree
    assert "Strongest dissent: STOP" in disagree
    assert "Backup `keep_current_minimal_systems`" in disagree
    assert "Next: Name the replacement before stopping." in disagree
    assert "- Canonical `Q1`" not in disagree
    assert "Source:" not in disagree
    disagree_canonical = disagree.split("  Backup", 1)[0]
    assert "Q1 KEEP the current storage stack." in disagree_canonical
    assert "`keep_current_minimal_systems`" in disagree_canonical

    cited = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:q03-policy",
                    "text": "Q03 KEEP the current pipeline architecture.",
                    "owner_branch_id": "branch:roster:keep_current_minimal_systems",
                }
            ],
            "ledger_revisions": [
                {"claim_id": "claim:q03-policy", "disposition": "adopt"}
            ],
            "evidence": [
                {
                    "claim_id": "claim:q03-policy",
                    "source_id": "source:q03",
                    "url": "https://example.com/q03-policy",
                }
            ],
            "sources": [
                {
                    "source_id": "source:q03",
                    "url": "https://example.com/q03-policy",
                }
            ],
            "followups": [],
        }
    )
    assert "Source: https://example.com/q03-policy" in cited

    agree = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:keep-a",
                    "text": "Q02 KEEP the current pipeline architecture.",
                    "owner_branch_id": "branch:roster:keep_current_minimal_systems",
                },
                {
                    "claim_id": "claim:keep-b",
                    "text": "Q02 KEEP current pipeline architecture with nf-core.",
                    "owner_branch_id": "branch:roster:seq_pipeline_nfcore_architect",
                },
            ],
            "ledger_revisions": [
                {"claim_id": "claim:keep-a", "disposition": "adopt"},
                {"claim_id": "claim:keep-b", "disposition": "adopt"},
            ],
            "evidence": [],
            "followups": [],
        }
    )
    assert agree.count("- Canonical `Q02`") == 1
    assert "lenses disagree" not in agree
    assert "Backup `seq_pipeline_nfcore_architect`" in agree
    agree_canonical = agree.split("  Backup", 1)[0]
    assert "Q02 KEEP current pipeline architecture with nf-core." in agree_canonical
    assert "`seq_pipeline_nfcore_architect`" in agree_canonical

    unkeyed = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:sibling",
                    "text": "Sibling paper remains worth adding.",
                    "owner_branch_id": "branch:roster:librarian",
                },
                {
                    "claim_id": "claim:gap",
                    "text": "Owner country is unknown.",
                    "owner_branch_id": "branch:roster:red-team",
                },
            ],
            "ledger_revisions": [
                {"claim_id": "claim:sibling", "disposition": "adopt"},
                {"claim_id": "claim:gap", "disposition": "followup_required"},
            ],
            "evidence": [],
            "followups": [],
        }
    )
    assert "Sibling paper remains worth adding." in unkeyed
    assert "Owner country is unknown." in unkeyed
    assert "- Canonical `claim:sibling`" in unkeyed
    assert "- Canonical `claim:gap`" in unkeyed


def test_ledger_findings_prints_bound_source_and_declared_status() -> None:
    two_urls = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:q04-a",
                    "text": "Q04 KEEP architecture A.",
                    "owner_branch_id": "branch:roster:keep_current_minimal_systems",
                },
                {
                    "claim_id": "claim:q04-b",
                    "text": "Q04 PATCH architecture B with nf-core.",
                    "owner_branch_id": "branch:roster:seq_pipeline_nfcore_architect",
                },
            ],
            "ledger_revisions": [
                {"claim_id": "claim:q04-a", "disposition": "adopt"},
                {"claim_id": "claim:q04-b", "disposition": "adopt"},
            ],
            "evidence": [
                {
                    "claim_id": "claim:q04-a",
                    "source_id": "source:a",
                    "url": "https://example.com/a",
                    "evidence_relation": "supports",
                },
                {
                    "claim_id": "claim:q04-b",
                    "source_id": "source:b",
                    "url": "https://example.com/b",
                    "evidence_relation": "partial",
                    "limitation_scope": "applies to clinical pipeline only",
                    "exact_gap": "no HPO packet on the retrieved page",
                    "counterevidence_source_ids": ["source:counter"],
                    "retrieved": False,
                },
            ],
            "followups": [],
        }
    )
    assert two_urls.count("- Canonical `Q04`") == 1
    assert "Source: https://example.com/a" in two_urls
    assert "Source: https://example.com/b" in two_urls
    assert "Epistemic: supports" in two_urls
    assert "Epistemic: partial" in two_urls
    assert "Limitation: applies to clinical pipeline only" in two_urls
    assert "Gap: no HPO packet on the retrieved page" in two_urls
    assert "Counterevidence: source:counter" in two_urls
    assert "Retrieved: false" in two_urls
    assert "confidence:" not in two_urls.lower()
    backup_block = two_urls.split("  Backup", 1)[1]
    assert "Source: https://example.com/" in backup_block

    body = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:body",
                    "text": "Sibling paper remains worth adding.",
                    "owner_branch_id": "branch:roster:librarian",
                }
            ],
            "ledger_revisions": [
                {"claim_id": "claim:body", "disposition": "adopt"}
            ],
            "evidence": [
                {
                    "claim_id": "claim:body",
                    "url": "https://example.com/paper",
                    "evidence_relation": "supports",
                    "limitation_scope": True,
                    "exact_gap": "not exactly verified in this retrieved source",
                }
            ],
            "followups": [],
        }
    )
    assert "Source: https://example.com/paper" in body
    assert "Epistemic: supports" in body
    assert "Limitation:" not in body
    assert "Gap:" not in body
    assert "confidence:" not in body.lower()

    silent = ResearchService._ledger_findings_section(
        {
            "claims": [
                {
                    "claim_id": "claim:silent",
                    "text": "Owner country is unknown.",
                    "owner_branch_id": "branch:roster:red-team",
                }
            ],
            "ledger_revisions": [
                {"claim_id": "claim:silent", "disposition": "followup_required"}
            ],
            "evidence": [{"claim_id": "claim:silent", "source_id": "source:empty"}],
            "followups": [],
        }
    )
    assert "Source:" not in silent
    assert "Epistemic:" not in silent
    assert "confidence:" not in silent.lower()


def test_ledger_sources_section_prints_unique_http_urls() -> None:
    section = _ledger_sources_section(
        {
            "sources": [
                {"url": "https://example.com/a"},
                {"url": "https://example.com/a"},
                {"final_url": "https://example.com/b"},
                {"url": "ftp://example.com/skip"},
                {"url": ""},
                {"observed_urls": ["https://example.com/c", "not-a-url"]},
            ],
            "evidence": [
                {
                    "url": "https://example.com/d",
                    "citation": {"url": "https://example.com/e"},
                }
            ],
            "absence_ledger": [
                {"checked_sources": [{"url": "https://example.com/f"}]}
            ],
        }
    )
    assert "## Sources from the ledger" in section
    assert section.count("https://example.com/a") == 1
    assert "- https://example.com/b" in section
    assert "- https://example.com/c" in section
    assert "- https://example.com/d" in section
    assert "- https://example.com/e" in section
    assert "- https://example.com/f" in section
    assert "ftp://example.com/skip" not in section
    assert _ledger_sources_section({"sources": [], "evidence": []}) == ""
