"""One shared contract-miss predicate for retry planning and failure handling.

A member that first returns ``SOURCE_PARENT_MISSING`` (recorded ``COMPLETED``
with ``staged: false`` because catalog immutability forbids rewriting a sealed
retrieval) and then ``INITIAL_PHASE_EMPTY`` was counted as one miss by the
failure handler and as two by the retry queue. The handler kept the branch
retryable, the queue refused another attempt, and the run sealed terminal with
a logical branch still ``RUNNING`` and absent from ``failed_branches``.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from research_swarm.service import ResearchService
from tests.test_client_selected_controller import (
    _hollow_envelope,
    _librarian_envelope,
    _lookup,
    _member_from_snapshot,
    _orphan_envelope,
    _script_by_branch,
)
from tests.test_dynamic_controller import artifact, profile_sink, request
from tests.test_specialist_profiles import profile as candidate_profile

MERGED_BRANCH = "branch:roster:merged"
MIXED_BRANCH = "branch:roster:mixed"
EMPTY_BRANCH = "branch:roster:empty"
ORPHAN_BRANCH = "branch:roster:orphan"
META_BRANCH = "branch:roster:meta"
MARKET_BRANCH = "branch:roster:market"
RULES_BRANCH = "branch:roster:rules"
CHALLENGE_BRANCH = "branch:roster:challenge"

ARCHIVED_PAYLOAD = (
    Path(__file__).resolve().parent / "fixtures" / "issue126_archived_payload.json"
)

# Scripted retention for the cycle tests. Not the archived raw bytes.
SYNTHETIC_RETENTION_MARKER = "archived payload bytes for"

TERMINAL_BRANCH_STATES = frozenset(
    {"MERGED", "STOPPED", "BLOCKED", "WAITING_FOR_INPUT"}
)

_PANEL_CAPABILITIES = {
    "merged": "DISCOVERY",
    "mixed": "SOURCE_TRACE",
    "empty": "ADVERSARIAL_CHECK",
    "orphan": "PRIMARY_DOC_ANALYSIS",
}

_ARCHIVED_CAPABILITIES = {
    "meta": "DOMAIN_ADJUDICATION",
    "market": "QUANTITATIVE_ANALYSIS",
    "rules": "PRIMARY_DOC_ANALYSIS",
    "challenge": "ADVERSARIAL_CHECK",
}


def _execute_four_member_panel(
    tmp_path: Path,
    *,
    suffix: str,
    script: dict[str, list[Any]],
    run_id: str | None = None,
    retention_root: Path | None = None,
) -> tuple[Any, ScriptedProvider]:
    snapshots = {
        member_id: candidate_profile(
            profile_id=f"fixture-{member_id}-{suffix}",
            capability=capability,
        )
        for member_id, capability in _PANEL_CAPABILITIES.items()
    }
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(snapshot, member_id=member_id)
            for member_id, snapshot in snapshots.items()
        ],
        selection_reason="Fixture panel for the mixed contract-miss chain.",
        panel_non_substitutability_reason=(
            "Discovery, source trace, primary-document analysis and adversarial "
            "check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(_script_by_branch(script))
    result = ResearchController(
        provider,
        RetentionStore(retention_root if retention_root is not None else tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (snapshot["profile_id"], snapshot["version"]): snapshot
                for snapshot in snapshots.values()
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        request(mode="AUTO"),
        run_id or f"run-issue-126-{suffix}",
        roster=roster,
    )
    return result, provider


def _mixed_chain_script() -> dict[str, list[Any]]:
    """The archived sequence on one member plus its two single-code controls."""

    return {
        MERGED_BRANCH: [
            _librarian_envelope(
                "https://example.com/issue126-merged",
                "The merged lens keeps its title.",
                source_id="merged-lead",
                claim_id="merged-claim",
            )
        ],
        MIXED_BRANCH: [
            _orphan_envelope(
                "https://example.test/issue126-mixed",
                source_id="mixed-orphan",
                claim_id="mixed-orphan-claim",
                quote="The mixed lens cites a ghost parent.",
            ),
            *[_hollow_envelope("in_progress") for _ in range(4)],
        ],
        EMPTY_BRANCH: [_hollow_envelope("in_progress") for _ in range(5)],
        ORPHAN_BRANCH: [
            _orphan_envelope(
                "https://example.test/issue126-orphan-first",
                source_id="orphan-first",
                claim_id="orphan-first-claim",
                quote="The control lens cites a ghost parent.",
            ),
            _orphan_envelope(
                "https://example.test/issue126-orphan-retry",
                source_id="orphan-retry",
                claim_id="orphan-retry-claim",
                quote="The control lens cites a ghost parent again.",
            ),
        ],
    }


def _branch(result: Any, branch_id: str) -> Any:
    return next(branch for branch in result.branches if branch.branch_id == branch_id)


def _attempts(result: Any, branch_id: str) -> list[Any]:
    return [attempt for attempt in result.attempts if attempt.branch_id == branch_id]


def _codes(result: Any, branch_id: str) -> list[str | None]:
    return [
        (attempt.outcome or {}).get("code") for attempt in _attempts(result, branch_id)
    ]


def _execute_and_seal(tmp_path: Path, *, suffix: str) -> tuple[Any, Any, str]:
    """Run the panel into a catalog-backed archive and seal it.

    Retention writes under ``<root>/runs/<run_id>`` exactly as the service
    does, so the terminal artifact index resolves the retained bytes.
    """

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(request(mode="AUTO"), owner_id="owner", client_id="codex")
    result, _provider = _execute_four_member_panel(
        tmp_path,
        suffix=suffix,
        script=_mixed_chain_script(),
        run_id=run.run_id,
        retention_root=tmp_path / "runs" / run.run_id,
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    service._finalize(run.run_id, result.state, result.to_dict(), lease.fencing_token)
    packet = base64.b64decode(
        service.read_artifact(run.run_id, "issue-packet-md")["data_base64"]
    ).decode("utf-8")
    return result, catalog.get_run(run.run_id, "owner", "codex"), packet


def _empty_then_parent_script(*, recover: bool) -> dict[str, list[Any]]:
    """Four empty titles, then the reassignment's malformed graph, then one parent retry."""

    if recover:
        tail: list[Any] = [
            _librarian_envelope(
                "https://example.com/issue184-parent-recovered",
                "The parent-miss retry lands a title whose parents exist.",
                source_id="recovered-lead",
                claim_id="recovered-claim",
            )
        ]
    else:
        tail = [
            _orphan_envelope(
                "https://example.test/issue184-parent-again",
                source_id="parent-again",
                claim_id="parent-again-claim",
                quote="The retry still cites a ghost parent.",
            )
        ]
    return {
        MERGED_BRANCH: [
            _librarian_envelope(
                "https://example.com/issue184-sibling",
                "The sibling lens keeps its title.",
                source_id="sibling-lead",
                claim_id="sibling-claim",
            )
        ],
        MIXED_BRANCH: [
            *[_hollow_envelope("in_progress") for _ in range(4)],
            _orphan_envelope(
                "https://example.test/issue184-parent-first",
                source_id="parent-first",
                claim_id="parent-first-claim",
                quote="Reassignment cites a ghost parent.",
            ),
            *tail,
        ],
        EMPTY_BRANCH: [
            _librarian_envelope(
                "https://example.com/issue184-empty-slot",
                "This control lens finishes.",
                source_id="empty-slot-lead",
                claim_id="empty-slot-claim",
            )
        ],
        ORPHAN_BRANCH: [
            _librarian_envelope(
                "https://example.com/issue184-orphan-slot",
                "This control lens finishes.",
                source_id="orphan-slot-lead",
                claim_id="orphan-slot-claim",
            )
        ],
    }


def test_initial_phase_empty_then_source_parent_missing_is_retried_once(
    tmp_path: Path,
) -> None:
    """Empty-lens misses do not consume the one parent-miss retry.

    Four INITIAL_PHASE_EMPTY attempts already sit on the branch when the
    reassignment raises SOURCE_PARENT_MISSING. That miss is still retried
    once. A second parent miss blocks, and the sibling lens stays merged.
    """

    result, provider = _execute_four_member_panel(
        tmp_path,
        suffix="empty-then-parent",
        script=_empty_then_parent_script(recover=False),
    )

    assert result.state == "COMPLETED"
    assert [attempt.status for attempt in _attempts(result, MIXED_BRANCH)] == [
        "FAILED",
        "FAILED",
        "FAILED",
        "FAILED",
        "COMPLETED",
        "COMPLETED",
    ]
    assert _codes(result, MIXED_BRANCH) == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "SOURCE_PARENT_MISSING",
        "SOURCE_PARENT_MISSING",
    ]
    assert _codes(result, MIXED_BRANCH).count("INITIAL_PHASE_EMPTY") == 4
    assert _branch(result, MIXED_BRANCH).status == "BLOCKED"
    assert _branch(result, MERGED_BRANCH).status == "MERGED"
    mixed = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == MIXED_BRANCH
    ]
    assert len(mixed) == 6
    assert mixed[5].contract_retry_code == "SOURCE_PARENT_MISSING"
    failed = {row["branch_id"]: row["code"] for row in result.failed_branches}
    assert failed.get(MIXED_BRANCH) == "SOURCE_PARENT_MISSING"


def test_source_parent_missing_retry_after_empty_can_merge(
    tmp_path: Path,
) -> None:
    result, provider = _execute_four_member_panel(
        tmp_path,
        suffix="empty-then-parent-merge",
        script=_empty_then_parent_script(recover=True),
    )

    assert result.state == "COMPLETED"
    assert _codes(result, MIXED_BRANCH)[:5] == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "SOURCE_PARENT_MISSING",
    ]
    assert _branch(result, MIXED_BRANCH).status == "MERGED"
    assert _branch(result, MERGED_BRANCH).status == "MERGED"
    assert any(
        source["url"] == "https://example.com/issue184-parent-recovered"
        for source in result.sources
    )
    mixed = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == MIXED_BRANCH
    ]
    assert len(mixed) == 6
    assert mixed[5].contract_retry_code == "SOURCE_PARENT_MISSING"
    assert not any(
        row["branch_id"] == MIXED_BRANCH for row in result.failed_branches
    )


def test_source_parent_missing_then_initial_phase_empty_blocks_the_branch(
    tmp_path: Path,
) -> None:
    result, provider = _execute_four_member_panel(
        tmp_path, suffix="mixed-chain", script=_mixed_chain_script()
    )

    assert result.state == "COMPLETED"
    assert [attempt.status for attempt in _attempts(result, MIXED_BRANCH)] == [
        "COMPLETED",
        "FAILED",
        "FAILED",
        "FAILED",
        "FAILED",
    ]
    assert _codes(result, MIXED_BRANCH) == [
        "SOURCE_PARENT_MISSING",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    assert _branch(result, MIXED_BRANCH).status == "BLOCKED"
    assert any(row["branch_id"] == MIXED_BRANCH for row in result.failed_branches)
    mixed_invocations = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == MIXED_BRANCH
    ]
    assert len(mixed_invocations) == 5
    assert mixed_invocations[1].contract_retry_code == "SOURCE_PARENT_MISSING"


def test_terminal_run_has_no_branch_stranded_without_an_attempt(
    tmp_path: Path,
) -> None:
    result, _ = _execute_four_member_panel(
        tmp_path, suffix="stranded", script=_mixed_chain_script()
    )

    stranded = [
        branch.branch_id
        for branch in result.branches
        if branch.status not in TERMINAL_BRANCH_STATES
        and not any(
            attempt.status in {"RUNNING", "PLANNED"}
            for attempt in _attempts(result, branch.branch_id)
        )
    ]
    assert stranded == []


def test_shared_predicate_counts_both_paths_alike(tmp_path: Path) -> None:
    """The archived divergence: the handler counted 1, the retry queue 2."""

    result, _ = _execute_four_member_panel(
        tmp_path, suffix="predicate", script=_mixed_chain_script()
    )

    attempts = _attempts(result, MIXED_BRANCH)
    queue_count = sum(
        1 for attempt in attempts if ResearchController._is_contract_retry_miss(attempt)
    )
    handler_count = ResearchController._contract_retry_miss_count(result, MIXED_BRANCH)
    assert (handler_count, queue_count) == (4, 4)


def test_merged_sibling_and_single_code_controls_survive(tmp_path: Path) -> None:
    result, _ = _execute_four_member_panel(
        tmp_path, suffix="controls", script=_mixed_chain_script()
    )

    assert _branch(result, MERGED_BRANCH).status == "MERGED"
    assert any(
        source["url"] == "https://example.com/issue126-merged"
        for source in result.sources
    )
    assert _branch(result, EMPTY_BRANCH).status == "BLOCKED"
    assert _codes(result, EMPTY_BRANCH) == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    assert _branch(result, ORPHAN_BRANCH).status == "BLOCKED"
    assert _codes(result, ORPHAN_BRANCH) == [
        "SOURCE_PARENT_MISSING",
        "SOURCE_PARENT_MISSING",
    ]
    failed = {row["branch_id"]: row["code"] for row in result.failed_branches}
    assert failed == {
        MIXED_BRANCH: "INITIAL_PHASE_EMPTY",
        EMPTY_BRANCH: "INITIAL_PHASE_EMPTY",
        ORPHAN_BRANCH: "SOURCE_PARENT_MISSING",
    }


def test_summaries_exclude_retrieved_but_unmerged_attempts(tmp_path: Path) -> None:
    result, _ = _execute_four_member_panel(
        tmp_path, suffix="summaries", script=_mixed_chain_script()
    )

    assert [row["branch_id"] for row in result.summaries] == [MERGED_BRANCH]


def test_issue_packet_names_the_mixed_chain_branch(tmp_path: Path) -> None:
    _result, run, packet = _execute_and_seal(tmp_path, suffix="packet")

    assert str(run.state) == "COMPLETED"
    sealed = run.result if isinstance(run.result, dict) else json.loads(run.result)
    assert any(
        row["branch_id"] == MIXED_BRANCH
        for row in (sealed.get("failed_branches") or [])
    )
    assert MIXED_BRANCH in packet
    assert EMPTY_BRANCH in packet
    assert ORPHAN_BRANCH in packet


def _load_archived_payload() -> dict[str, Any]:
    return json.loads(ARCHIVED_PAYLOAD.read_text(encoding="utf-8"))


def _envelopes_with_artifacts(raw_envelopes: dict[str, list[dict[str, Any]]]) -> dict[str, list[Any]]:
    """Attach synthetic retention bytes so merge can run.

    This is a controller-cycle fixture, not a faithful evidence
    reconciliation: the raw bytes are the marker string, not the copy's
    retained files.
    """

    script: dict[str, list[Any]] = {}
    for branch_id, envelopes in raw_envelopes.items():
        attached: list[Any] = []
        for envelope in envelopes:
            item = dict(envelope)
            output = item.get("output") or {}
            artifacts = []
            for source in output.get("sources") or []:
                if not isinstance(source, dict) or not source.get("source_id"):
                    continue
                artifacts.append(
                    artifact(
                        str(source["source_id"]),
                        str(source.get("url") or "https://example.test/archived"),
                        f"{SYNTHETIC_RETENTION_MARKER} {source['source_id']}",
                    )
                )
            if artifacts:
                item["artifacts"] = artifacts
            attached.append(item)
        script[branch_id] = attached
    return script


def _execute_archived_panel(
    tmp_path: Path,
    *,
    suffix: str,
    run_id: str | None = None,
    retention_root: Path | None = None,
) -> tuple[Any, ScriptedProvider, dict[str, Any]]:
    payload = _load_archived_payload()
    snapshots = {
        member_id: candidate_profile(
            profile_id=f"fixture-{member_id}-{suffix}",
            capability=capability,
        )
        for member_id, capability in _ARCHIVED_CAPABILITIES.items()
    }
    roster = build_roster(
        roster_id=f"offline-archived-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(snapshot, member_id=member_id)
            for member_id, snapshot in snapshots.items()
        ],
        selection_reason="Archived mixed-miss payload re-execution.",
        panel_non_substitutability_reason=(
            "Domain adjudication, quantitative analysis, primary-document "
            "analysis and adversarial check are non-substitutable."
        ),
    )
    script = _envelopes_with_artifacts(payload["envelopes"])
    # The archive stored two attempts. The sealed cap is 5, so three more
    # hollows are required before a roster member blocks.
    for branch_id in (CHALLENGE_BRANCH, RULES_BRANCH):
        script[branch_id].extend(_hollow_envelope("in_progress") for _ in range(3))
    provider = ScriptedProvider(_script_by_branch(script))
    result = ResearchController(
        provider,
        RetentionStore(retention_root if retention_root is not None else tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (snapshot["profile_id"], snapshot["version"]): snapshot
                for snapshot in snapshots.values()
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        payload["request"],
        run_id or f"run-issue-126-archived-{suffix}",
        roster=roster,
    )
    return result, provider, payload


def test_archived_payload_fixture_declares_synthetic_retention_bytes() -> None:
    """Cycle tests must not be mistaken for recovered archive evidence."""

    payload = _load_archived_payload()
    declared = json.dumps(payload["provenance"]).casefold()
    assert "synthetic" in declared
    assert "not a faithful evidence reconciliation" in declared
    helper_src = Path(__file__).read_text(encoding="utf-8")
    assert "SYNTHETIC_RETENTION_MARKER" in helper_src
    assert SYNTHETIC_RETENTION_MARKER in helper_src


def test_archived_payload_reexecutes_the_failure_cycle(tmp_path: Path) -> None:
    """Controller cycle from archived worker JSON, synthetic retention bytes.

    ``scripts/replay_sealed_run.py`` re-merges COMPLETED ``attempt_outputs``
    and can BLOCK ``challenge`` via ``_block_member_merge_failure`` on the
    first attempt. That is not the stranded-branch cycle: the original miss
    is ``_fail_initial_phase_empty`` on the retry. This test drives that
    handler with the archived structuredOutput. Retention bytes are the
    synthetic marker, not the copy's retained files.
    """

    result, provider, payload = _execute_archived_panel(tmp_path, suffix="archived")

    assert payload["provenance"]["original_run_id"] == "rs_01M1S3RDX9MS7ZTYS3RCD6GYHA"
    assert payload["provenance"]["archived_challenge_status"] == "RUNNING"
    assert result.state == "COMPLETED"
    assert [attempt.status for attempt in _attempts(result, CHALLENGE_BRANCH)] == [
        "COMPLETED",
        "FAILED",
        "FAILED",
        "FAILED",
        "FAILED",
    ]
    assert _codes(result, CHALLENGE_BRANCH) == [
        "SOURCE_PARENT_MISSING",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    assert _branch(result, CHALLENGE_BRANCH).status == "BLOCKED"
    assert _branch(result, META_BRANCH).status == "MERGED"
    assert _branch(result, MARKET_BRANCH).status == "MERGED"
    assert _branch(result, RULES_BRANCH).status == "BLOCKED"
    failed = {row["branch_id"]: row["code"] for row in result.failed_branches}
    assert failed[CHALLENGE_BRANCH] == "INITIAL_PHASE_EMPTY"
    assert failed[RULES_BRANCH] == "INITIAL_PHASE_EMPTY"
    assert CHALLENGE_BRANCH not in [row["branch_id"] for row in result.summaries]
    attempts = _attempts(result, CHALLENGE_BRANCH)
    queue_count = sum(
        1 for attempt in attempts if ResearchController._is_contract_retry_miss(attempt)
    )
    handler_count = ResearchController._contract_retry_miss_count(
        result, CHALLENGE_BRANCH
    )
    assert (handler_count, queue_count) == (4, 4)
    challenge_invocations = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == CHALLENGE_BRANCH
    ]
    assert len(challenge_invocations) == 5
    stranded = [
        branch.branch_id
        for branch in result.branches
        if branch.status not in TERMINAL_BRANCH_STATES
        and not any(
            attempt.status in {"RUNNING", "PLANNED"}
            for attempt in _attempts(result, branch.branch_id)
        )
    ]
    assert stranded == []


def test_archived_payload_issue_packet_names_challenge(tmp_path: Path) -> None:
    """Issue packet names challenge after the synthetic-byte cycle, not recovered evidence."""

    payload = _load_archived_payload()
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(payload["request"], owner_id="owner", client_id="codex")
    result, _provider, _payload = _execute_archived_panel(
        tmp_path,
        suffix="archived-packet",
        run_id=run.run_id,
        retention_root=tmp_path / "runs" / run.run_id,
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    service._finalize(run.run_id, result.state, result.to_dict(), lease.fencing_token)
    packet = base64.b64decode(
        service.read_artifact(run.run_id, "issue-packet-md")["data_base64"]
    ).decode("utf-8")
    sealed_run = catalog.get_run(run.run_id, "owner", "codex")
    sealed = (
        sealed_run.result
        if isinstance(sealed_run.result, dict)
        else json.loads(sealed_run.result)
    )
    assert any(
        row["branch_id"] == CHALLENGE_BRANCH
        for row in (sealed.get("failed_branches") or [])
    )
    assert CHALLENGE_BRANCH in packet
    assert RULES_BRANCH in packet
    assert "INITIAL_PHASE_EMPTY" in packet
