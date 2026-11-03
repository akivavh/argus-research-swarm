"""Issue #89: idempotent claim/source/attempt/followup ids; missing parent degrades."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.controller import (
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
    ResearchController,
    _safe_id,
)
from research_swarm.prefixed_ids import strip_repeated_prefix
from research_swarm.provider import (
    ProviderInvocation,
    ScriptedProvider,
    WorkerOutput,
    _build_prompt,
)
from research_swarm.research_record import (
    build_research_record,
    compact_ingest,
)
from research_swarm.roster import build_roster, derive_lens_origin
from research_swarm.service import ResearchService
from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE
from tests.test_client_selected_controller import _lookup, _member_from_snapshot
from tests.test_dynamic_controller import claim, output, request, source
from tests.test_runtime_contract_policy import empty_output
from tests.test_specialist_profiles import profile as make_profile
from tests.test_source_graph_issue85 import _attempt, _branch


PARENT_CLAIM_ID = "claim:attempt:branch:roster:m2:2:claim:d7-40-70"
DOUBLED_PARENT_CLAIM_ID = f"claim:{PARENT_CLAIM_ID}"
PARENT_TEXT = "Density 40 to 70 is the retained parent finding."
CHILD_TEXT = "Round 2 cites the parent claim with a doubled prefix."
SIBLING_TEXT = "Sibling member finding stays on the ledger."


def _panel_roster(root: Path, *, roster_id: str) -> dict[str, Any]:
    first = MINIMAL_ROSTER_PROFILE
    sibling = make_profile(
        profile_id="test-panel-sibling-issue89",
        version="1.0.0",
        capability="SOURCE_TRACE",
        required_inputs=[],
    )
    from research_swarm.profiles import ProfileRegistry

    registry = ProfileRegistry(root / "profile-registry")
    try:
        registry.get(sibling["profile_id"], sibling["version"])
    except Exception:
        registry.register(sibling)

    def _member(snapshot: dict[str, Any], member_id: str) -> dict[str, Any]:
        focus = f"Issue 89 lens {member_id}."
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

    return build_roster(
        roster_id=roster_id,
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member(first, "m1"),
            _member(sibling, "m2"),
        ],
        selection_reason="Offline two-member panel for claim parent canonicalization.",
        panel_non_substitutability_reason="Two methods, not interchangeable.",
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


def _envelope(
    source_id: str,
    url: str,
    claim_id: str,
    text: str,
    *,
    parent_claim_id: str | None = None,
) -> dict[str, Any]:
    row = claim(claim_id, source_id, text, text)
    row["parent_claim_id"] = parent_claim_id
    return output(
        sources=[
            source(
                source_id,
                url,
                kind="material",
                authority="primary_repository",
                access_state="retrieved",
            )
        ],
        claims=[row],
        summary=text,
        stop_reason="No novel useful next action remains.",
    )


def test_safe_id_is_idempotent_for_claim_source_attempt_followup() -> None:
    assert _safe_id("claim", "claim:claim:X") == _safe_id("claim", "claim:X") == "claim:X"
    assert _safe_id("claim", "X") == "claim:X"
    assert _safe_id("source", "source:source:web:zhou") == "source:web:zhou"
    assert _safe_id("attempt", "attempt:attempt:branch:roster:m1:1") == (
        "attempt:branch:roster:m1:1"
    )
    assert _safe_id("followup", "followup:followup:gap-1") == "followup:gap-1"
    namespaced = _safe_id("claim", f"attempt:branch:roster:m2:2:{PARENT_CLAIM_ID}")
    assert namespaced.startswith("claim:attempt:")
    assert "claim:claim:" not in namespaced
    assert strip_repeated_prefix("claim", DOUBLED_PARENT_CLAIM_ID) == PARENT_CLAIM_ID
    assert strip_repeated_prefix("claim", "local-id") == "local-id"


def test_worker_output_collapses_doubled_claim_and_source_prefixes() -> None:
    payload = empty_output(
        claims=[
            claim(
                DOUBLED_PARENT_CLAIM_ID,
                "source:source:lead-1",
                PARENT_TEXT,
                PARENT_TEXT,
            )
        ],
        sources=[
            source(
                "source:source:lead-1",
                "https://example.com/parent",
                parent="source:source:seed:1",
                kind="material",
                authority="primary_repository",
                access_state="retrieved",
            )
        ],
    )
    payload["claims"][0]["parent_claim_id"] = DOUBLED_PARENT_CLAIM_ID
    parsed = WorkerOutput.from_mapping(payload)
    row = parsed.claims[0]
    assert row["claim_id"] == PARENT_CLAIM_ID
    assert row["parent_claim_id"] == PARENT_CLAIM_ID
    assert row["source_id"] == "source:lead-1"
    assert parsed.sources[0]["source_id"] == "source:lead-1"
    assert parsed.sources[0]["parent_source_id"] == "source:seed:1"


def test_continuation_prompt_forbids_reprefixing_prior_ids(tmp_path: Path) -> None:
    ingest = compact_ingest(
        build_research_record(
            {
                "run_id": "rs_parent",
                "state": "COMPLETED",
                "selection_mode": "CLIENT_SELECTED",
                "request": {"question": "q", "deliverable": "d", "owner_context": []},
                "claims": [
                    {
                        "claim_id": PARENT_CLAIM_ID,
                        "text": PARENT_TEXT,
                        "source_id": "source-a",
                        "relation": "supports",
                    }
                ],
                "sources": [
                    {
                        "source_id": "source-a",
                        "url": "https://example.com/parent",
                        "access_state": "retrieved",
                        "title": "Parent",
                    }
                ],
                "evidence": [],
                "ledger_revisions": [],
                "absence_ledger": [],
                "followups": [],
                "gaps": [],
                "search_breadth_challenges": [],
            },
            state="COMPLETED",
            contract_document=None,
            failure_notice="",
            inaccessible_audit_notice="",
        )
    )
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-continued",
            attempt_id="attempt:1",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:principal",
                "capability": "DISCOVERY",
                "objective": "Continue from the prior record.",
            },
            request={
                "question": "What remains after the prior run?",
                "deliverable": "A source-bound brief",
                "mode": "SINGLE",
                "visibility": "shared",
            },
            prior_research_record=ingest,
            trace_dir=tmp_path,
        )
    )
    prefix = prompt.split("\n\n", 1)[0]
    assert "already carry their prefix" in prefix
    assert "never prepend" in prefix


def test_doubled_parent_claim_id_resolves_to_prior_claim() -> None:
    """Restage already-namespaced attempt_outputs (the #86 / live #89 shape)."""

    prior_id = PARENT_CLAIM_ID
    child_local = "claim:claim:attempt:rs_child:branch:roster:m1:1:claim:child"
    m1 = _branch("m1")
    m2 = _branch("m2")
    attempts = [_attempt("m1"), _attempt("m2")]
    prior_claim = {
        "claim_id": prior_id,
        "parent_claim_id": None,
        "text": PARENT_TEXT,
        "claim_type": "material",
        "is_atomic": True,
        "temporal_scope": "current_snapshot",
        "owner_branch_id": "branch:roster:m2",
        "declaration_kind": "prior_claim",
    }
    sibling_source = source(
        "source:attempt:branch:roster:m2:1:sibling",
        "https://example.com/sibling",
        kind="material",
        authority="primary_repository",
        access_state="retrieved",
    )
    child_source = source(
        "source:attempt:branch:roster:m1:1:child",
        "https://example.com/child",
        kind="material",
        authority="primary_repository",
        access_state="retrieved",
    )
    child_claim = claim(child_local, child_source["source_id"], CHILD_TEXT, CHILD_TEXT)
    child_claim["parent_claim_id"] = DOUBLED_PARENT_CLAIM_ID
    sibling_claim = claim(
        "claim:attempt:branch:roster:m2:1:sibling",
        sibling_source["source_id"],
        SIBLING_TEXT,
        SIBLING_TEXT,
    )
    result = ControllerResult(
        run_id="run-issue89-restage",
        request=request(mode="AUTO"),
        selection_mode="CLIENT_SELECTED",
        branches=[m1, m2],
        attempts=attempts,
        claims=[prior_claim],
        staged_results={
            attempts[0].attempt_id: {
                "branch_id": m1.branch_id,
                "output": output(sources=[child_source], claims=[child_claim]),
            },
            attempts[1].attempt_id: {
                "branch_id": m2.branch_id,
                "output": output(sources=[sibling_source], claims=[sibling_claim]),
            },
        },
    )
    controller = ResearchController(
        ScriptedProvider([]), checkpoint_sink=lambda _cp: None
    )
    controller._active_result = result
    branch_index = {branch.branch_id: branch for branch in result.branches}
    controller._merge_staged_results(
        result,
        branch_index,
        {row["source_id"]: row for row in result.sources},
        {row["claim_id"]: row for row in result.claims},
        {},
    )

    assert not any(
        row.get("code") == "CLAIM_PARENT_MISSING" for row in result.failed_branches
    )
    child_row = next(item for item in result.claims if item["text"] == CHILD_TEXT)
    assert child_row["parent_claim_id"] == prior_id
    assert "claim:claim:" not in child_row["parent_claim_id"]
    assert any(item["text"] == SIBLING_TEXT for item in result.claims)
    assert result.error is None


def test_missing_parent_clears_link_and_keeps_sibling_claims(tmp_path: Path) -> None:
    librarian = make_profile(
        profile_id="fixture-librarian-claim-parent-missing",
        capability="DISCOVERY",
    )
    red_team = make_profile(
        profile_id="fixture-red-team-claim-parent-missing",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id="offline-claim-parent-missing-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Missing parent must not empty the record.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    orphan = claim("child", "lead-1", CHILD_TEXT, CHILD_TEXT)
    orphan["parent_claim_id"] = "ghost-parent-nowhere"
    sibling = claim("sibling", "lead-2", SIBLING_TEXT, SIBLING_TEXT)
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "lead-1",
                        "https://example.com/orphan",
                        kind="material",
                        authority="primary_repository",
                        access_state="retrieved",
                    )
                ],
                claims=[orphan],
            ),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/sibling",
                        kind="material",
                        authority="primary_repository",
                        access_state="retrieved",
                    )
                ],
                claims=[sibling],
            ),
        ]
    )
    catalog = Catalog(tmp_path)
    panel_request = request(mode="AUTO")
    run = catalog.start_run(panel_request, "owner", "client", "claim-parent-missing")
    result = ResearchController(
        provider,
        profile_selection_sink=lambda *args, **kwargs: dict(
            catalog.archive_profile_selection(
                run.run_id,
                args[1],
                args[2],
                args[3],
                args[4],
                "owner",
                "client",
            )
        ),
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
    texts = {item["text"] for item in result.claims}
    assert CHILD_TEXT in texts
    assert SIBLING_TEXT in texts
    child_row = next(item for item in result.claims if item["text"] == CHILD_TEXT)
    assert child_row["parent_claim_id"] is None
    assert any("CLAIM_PARENT_MISSING" in warning for warning in result.warnings)
    assert any(
        "ghost-parent" in str(row.get("claim_text") or "")
        or "CLAIM_PARENT_MISSING" in str(row.get("claim_text") or "")
        for row in result.absence_ledger
    )
    assert result.contract_ready is True


def test_continue_research_doubled_prefix_resolves_and_emits_contract(
    tmp_path: Path,
) -> None:
    round1 = {
        "branch:roster:m1": _envelope(
            "parent-page",
            "https://example.com/parent-page",
            "c-parent",
            PARENT_TEXT,
        ),
        "branch:roster:m2": _envelope(
            "r1-m2",
            "https://example.com/r1-m2",
            "c-m2-r1",
            "Round 1 member two finding.",
        ),
    }

    def script(invocation: Any) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if invocation.prior_research_record is None:
            return round1[branch_id]
        if branch_id == "branch:roster:m2":
            return _envelope(
                "r2-m2",
                "https://example.com/r2-m2",
                "c-m2-r2",
                SIBLING_TEXT,
            )
        prior_claims = [
            str(row.get("claim_id"))
            for row in (invocation.prior_research_record.get("claims") or [])
            if row.get("claim_id")
        ]
        parent_claim = next(item for item in prior_claims if "c-parent" in item)
        return _envelope(
            "child-follow",
            "https://example.com/child-follow",
            "c-child",
            CHILD_TEXT,
            parent_claim_id=f"claim:{parent_claim}",
        )

    provider = ScriptedProvider(script, resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    roster1 = _panel_roster(service.root, roster_id="issue89-lineage-r1")
    started = service.start_research(
        {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
        },
        idempotency_key="issue89-lineage-r1",
        roster=roster1,
    )
    service.supervise(started["run_id"])
    round1_view = service.get_research(started["run_id"], include_record=True)
    assert round1_view["state"] == "COMPLETED"
    round1_claim_ids = {
        row.get("claim_id")
        for row in (round1_view["research_record"].get("claims") or [])
    }

    roster2 = _panel_roster(service.root, roster_id="issue89-lineage-r2")
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
            "mode": "PANEL",
        },
        idempotency_key="issue89-lineage-r2",
        roster=roster2,
    )
    service.supervise(continued["run_id"])
    round2 = service.get_research(continued["run_id"], include_record=True)
    assert round2["state"] == "COMPLETED", round2.get("result")
    record = round2["research_record"]
    texts = {str(row.get("text") or "") for row in record["claims"]}
    assert CHILD_TEXT in texts
    assert SIBLING_TEXT in texts
    child_claim = next(
        row for row in record["claims"] if row.get("text") == CHILD_TEXT
    )
    assert child_claim.get("parent_claim_id") in round1_claim_ids
    assert "claim:claim:" not in str(child_claim.get("parent_claim_id") or "")
    assert record.get("contract_emitted") is True
