"""Regression for issue #85: self-parent on a shared source_index.

The live path (execute / _merge_staged_results) builds one source_index and
reuses it while merging every staged member of a CLIENT_SELECTED wave. A
popular URL aliased onto a seed and onto sibling fetches must not persist
parent_source_id equal to the node's own id, and a SOURCE_GRAPH_CYCLE must
not poison later members.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.controller import (
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
    ResearchController,
    rewrite_registered_parent_ids,
)
from research_swarm.provider import ScriptedProvider
from tests.test_client_selected_controller import (
    _lookup,
    _member_from_snapshot,
    _script_by_branch,
)
from tests.test_dynamic_controller import (
    artifact,
    claim,
    output,
    profile_sink,
    request,
    source,
)
from tests.test_specialist_profiles import profile as candidate_profile
from research_swarm.roster import build_roster
from research_swarm.retention import RetentionStore


SEED_URL = "https://www.mdpi.com/1660-4601/19/15/9251"
PMC_URL = "https://pmc.ncbi.nlm.nih.gov/articles/PMC9367723"
EPMC_URL = "https://europepmc.org/articles/PMC9367723"
PDF_URL = "https://www.mdpi.com/1660-4601/19/15/9251/pdf?version=1659692868"
SIBLING_URL = "https://example.test/unrelated-sibling"
PAPER = "Zhou 2022 clutter paper body used as content identity."
SIBLING = "Independent sibling stays representable after the popular paper aliases."


def test_rewrite_nulls_aliased_self_parent_when_seed_still_in_index() -> None:
    """Seed remains in the index (stale or not yet popped) but is aliased here.

    Production change that would make this fail: skip rewrite when parent is
    already in source_index, so the canonical node keeps parent=seed and the
    alias seed→canonical becomes a self-parent once the seed is walked.
    """

    canonical = "source:attempt:branch:roster:m4:1:source:web:zhou-pmc"
    seed = "source:seed:13"
    node = {"source_id": canonical, "parent_source_id": seed}
    seed_node = {"source_id": seed, "parent_source_id": None}
    source_index = {canonical: node, seed: seed_node}
    aliases = {
        seed: canonical,
        "source:attempt:branch:roster:m1:1:source:epmc:zhou-2022": canonical,
        "source:attempt:branch:roster:m1:1:source:fail:mdpi-9251": seed,
    }
    rewrite_registered_parent_ids([node], source_index, aliases)
    assert node["parent_source_id"] is None


def _material(source_id: str, url: str, *, parent: str | None = None) -> dict[str, Any]:
    return source(
        source_id,
        url,
        parent=parent,
        kind="material",
        authority="primary_publisher",
        scope="about_the_world",
        access_state="retrieved",
    )


def _paper_envelope(
    source_id: str,
    url: str,
    *,
    parent: str = "source:seed:1",
    claim_id: str | None = None,
) -> dict[str, Any]:
    cid = claim_id or f"{source_id}-claim"
    return {
        "output": output(
            sources=[_material(source_id, url, parent=parent)],
            claims=[claim(cid, source_id, PAPER, PAPER)],
        ),
        "artifacts": [artifact(source_id, url, PAPER)],
        "num_turns": 2,
    }


def test_five_member_wave_aliases_popular_url_without_self_parent_or_cycle(
    tmp_path: Path,
) -> None:
    """CLIENT_SELECTED merges every member in one wave on one source_index."""

    librarian = candidate_profile(
        profile_id="fixture-librarian-zhou-wave",
        capability="DISCOVERY",
    )
    tracer = candidate_profile(
        profile_id="fixture-tracer-zhou-wave",
        capability="SOURCE_TRACE",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-zhou-wave",
        capability="ADVERSARIAL_CHECK",
    )
    primary = candidate_profile(
        profile_id="fixture-primary-zhou-wave",
        capability="PRIMARY_DOC_ANALYSIS",
    )
    method = candidate_profile(
        profile_id="fixture-method-zhou-wave",
        capability="SCIENTIFIC_METHOD",
    )
    snapshots = [librarian, tracer, red_team, primary, method]
    roster = build_roster(
        roster_id="offline-zhou-wave",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(tracer, member_id="tracer"),
            _member_from_snapshot(red_team, member_id="red-team"),
            _member_from_snapshot(primary, member_id="primary"),
            _member_from_snapshot(method, member_id="method"),
        ],
        selection_reason="Five-lens wave for popular-URL alias merge.",
        panel_non_substitutability_reason=(
            "Discovery, trace, adversarial check, primary analysis and "
            "method audit are non-substitutable."
        ),
    )
    script = {
        "branch:roster:librarian": [_paper_envelope("zhou-pmc", PMC_URL)],
        "branch:roster:tracer": [_paper_envelope("zhou-mdpi", SEED_URL)],
        "branch:roster:red-team": [
            {
                "output": output(
                    sources=[_material("sibling", SIBLING_URL)],
                    claims=[claim("sibling-claim", "sibling", SIBLING, SIBLING)],
                ),
                "artifacts": [artifact("sibling", SIBLING_URL, SIBLING)],
                "num_turns": 2,
            }
        ],
        "branch:roster:primary": [_paper_envelope("zhou-epmc", EPMC_URL)],
        "branch:roster:method": [
            _paper_envelope("zhou-pdf", PDF_URL, parent="source:seed:1")
        ],
    }
    result = ResearchController(
        ScriptedProvider(_script_by_branch(script)),
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(row["profile_id"], row["version"]): row for row in snapshots}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        request(mode="AUTO", seed_urls=[SEED_URL]),
        "run-zhou-shared-index-wave",
        roster=roster,
    )

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "SOURCE_GRAPH_CYCLE" for row in result.failed_branches
    )
    for item in result.sources:
        assert item.get("parent_source_id") != item["source_id"]
    canonical = next(
        item
        for item in result.sources
        if item.get("url") in {PMC_URL, EPMC_URL, SEED_URL, PDF_URL}
        and item.get("kind") in {"material", "corroborating", "contradictory"}
    )
    if result.source_aliases.get("source:seed:1") == canonical["source_id"]:
        assert canonical["parent_source_id"] is None
    assert any(item.get("url") == SIBLING_URL for item in result.sources)


def _branch(member_id: str, seed_id: str = "source:seed:1") -> DynamicBranch:
    return DynamicBranch(
        branch_id=f"branch:roster:{member_id}",
        parent_branch_id="branch:roster-root",
        capability="DISCOVERY",
        objective=f"Retrieve the popular paper as {member_id}.",
        status="RUNNING",
        source_ids=(seed_id,),
        idempotency_key=f"branch-key:{member_id}",
    )


def _attempt(member_id: str) -> DynamicAttempt:
    return DynamicAttempt(
        attempt_id=f"attempt:branch:roster:{member_id}:1",
        branch_id=f"branch:roster:{member_id}",
        session_id=f"session:{member_id}",
        status="COMPLETED",
        idempotency_key=f"attempt-key:{member_id}",
    )


def _retained(source_id: str, sha256: str) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "canonical_sha256": sha256,
        "canonical_path": f"sources/canonical/{source_id}.txt",
        "raw_sha256": sha256,
        "payload_kind": "host_http_response",
        "raw_http_response_verified": True,
    }


def test_stale_shared_index_cannot_mint_self_parent_across_staged_members() -> None:
    """Live shape: several staged fetches of the same paper, one reused index.

    The extra index entry is the failure mode of execute() when source_index
    is built once and then diverges from result.sources (a removed seed or a
    prior snapshot still keyed). Production change that would make this fail:
    resolve parent_source_id against that stale index without refreshing from
    result.sources, so an alias lands on the node's own id.
    """

    seed_id = "source:seed:1"
    ghost_id = "source:attempt:branch:roster:m1:1:source:fail:mdpi-9251"
    pmc_id = "source:attempt:branch:roster:m4:1:source:web:zhou-pmc"
    mdpi_id = "source:attempt:branch:roster:m5:1:source:zhou-2022-mdpi"
    sibling_id = "source:attempt:branch:roster:m2:1:source:sibling"
    paper_sha = "ab" * 32
    seed = {
        "source_id": seed_id,
        "parent_source_id": None,
        "kind": "lead",
        "url": SEED_URL,
        "title": "Owner-provided seed",
        "publisher": "",
        "authority": "none",
        "scope": "about_source_content",
        "observed_at": "2026-01-01T00:00:00+00:00",
        "access_state": "observed",
        "artifact_ref": None,
        "exact_gap": "Seed must be retrieved.",
        "branch_id": "branch:roster-root",
        "origin_event_id": None,
        "declared_audit_source": True,
        "declaration_kind": "seed_url",
    }
    ghost = {
        "source_id": ghost_id,
        "parent_source_id": ghost_id,
        "kind": "material",
        "url": SEED_URL,
        "title": "stale mdpi fetch",
        "publisher": "",
        "authority": "primary_publisher",
        "scope": "about_the_world",
        "observed_at": "2026-01-01T00:00:00+00:00",
        "access_state": "retrieved",
        "artifact_ref": {"path": "stale.txt", "sha256": paper_sha},
        "exact_gap": None,
        "branch_id": "branch:roster:m1",
        "origin_event_id": None,
        "observed_urls": [SEED_URL],
    }
    m4 = _branch("m4")
    m5 = _branch("m5")
    m2 = _branch("m2")
    attempts = [_attempt("m4"), _attempt("m5"), _attempt("m2")]
    result = ControllerResult(
        run_id="run-stale-shared-index",
        request=request(mode="AUTO", seed_urls=[SEED_URL]),
        selection_mode="CLIENT_SELECTED",
        branches=[m4, m5, m2],
        attempts=attempts,
        sources=[seed],
        source_aliases={ghost_id: seed_id, seed_id: ghost_id},
        retained_artifacts=[
            _retained(pmc_id, paper_sha),
            _retained(mdpi_id, paper_sha),
            _retained(sibling_id, "cd" * 32),
        ],
        staged_results={
            attempts[0].attempt_id: {
                "branch_id": m4.branch_id,
                "output": output(
                    sources=[_material(pmc_id, PMC_URL, parent=seed_id)],
                    claims=[claim("pmc-claim", pmc_id, PAPER, PAPER)],
                ),
            },
            attempts[1].attempt_id: {
                "branch_id": m5.branch_id,
                "output": output(
                    sources=[_material(mdpi_id, SEED_URL, parent=seed_id)],
                    claims=[claim("mdpi-claim", mdpi_id, PAPER, PAPER)],
                ),
            },
            attempts[2].attempt_id: {
                "branch_id": m2.branch_id,
                "output": output(
                    sources=[_material(sibling_id, SIBLING_URL)],
                    claims=[claim("sibling-claim", sibling_id, SIBLING, SIBLING)],
                ),
            },
        },
    )
    controller = ResearchController(
        ScriptedProvider([]), checkpoint_sink=lambda _cp: None
    )
    controller._active_result = result
    branch_index = {branch.branch_id: branch for branch in result.branches}
    source_index = {seed_id: seed, ghost_id: ghost}
    claim_index: dict[str, dict[str, Any]] = {}
    retained_index = {
        row["source_id"]: row for row in result.retained_artifacts
    }
    controller._merge_staged_results(
        result, branch_index, source_index, claim_index, retained_index
    )

    assert not any(
        row.get("code") == "SOURCE_GRAPH_CYCLE" for row in result.failed_branches
    )
    for item in result.sources:
        assert item.get("parent_source_id") != item["source_id"]
    zhou = next(item for item in result.sources if item.get("url") == PMC_URL)
    if result.source_aliases.get(seed_id) == zhou["source_id"]:
        assert zhou["parent_source_id"] is None
    assert any(item.get("url") == SIBLING_URL for item in result.sources)
    assert len(result.claims) >= 2


def test_reduced_real_attempt_outputs_have_no_self_parent_or_cycle() -> None:
    """Fixture derived from rs_01M1N0PT1R55CKDKAZGHW5R8W3 attempt_outputs."""

    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "issue85_zhou_staged.json").read_text(
            encoding="utf-8"
        )
    )
    seed_id = fixture["seed"]["source_id"]
    seed_url = fixture["seed"]["url"]
    seed = {
        "source_id": seed_id,
        "parent_source_id": None,
        "kind": "lead",
        "url": seed_url,
        "title": "Owner-provided seed",
        "publisher": "",
        "authority": "none",
        "scope": "about_source_content",
        "observed_at": "2026-01-01T00:00:00+00:00",
        "access_state": "observed",
        "artifact_ref": None,
        "exact_gap": "Seed must be retrieved.",
        "branch_id": "branch:roster-root",
        "origin_event_id": None,
        "declared_audit_source": True,
        "declaration_kind": "seed_url",
    }
    branches: list[DynamicBranch] = []
    attempts: list[DynamicAttempt] = []
    staged: dict[str, dict[str, Any]] = {}
    retained: list[dict[str, Any]] = []
    for member in fixture["members"]:
        member_id = str(member["branch_id"]).rsplit(":", 1)[-1]
        branches.append(_branch(member_id, seed_id=seed_id))
        attempt = DynamicAttempt(
            attempt_id=member["attempt_id"],
            branch_id=member["branch_id"],
            session_id=f"session:{member_id}",
            status="COMPLETED",
            idempotency_key=f"attempt-key:{member_id}",
        )
        attempts.append(attempt)
        staged[attempt.attempt_id] = {
            "branch_id": member["branch_id"],
            "output": output(
                sources=list(member["sources"]),
                claims=list(member["claims"]),
            ),
        }
        retained.extend(member.get("retained") or [])
    result = ControllerResult(
        run_id="run-issue85-zhou-fixture",
        request=request(mode="AUTO", seed_urls=[seed_url]),
        selection_mode="CLIENT_SELECTED",
        branches=branches,
        attempts=attempts,
        sources=[seed],
        retained_artifacts=retained,
        staged_results=staged,
    )
    controller = ResearchController(
        ScriptedProvider([]), checkpoint_sink=lambda _cp: None
    )
    controller._active_result = result
    branch_index = {branch.branch_id: branch for branch in result.branches}
    source_index = {seed_id: seed}
    controller._merge_staged_results(
        result,
        branch_index,
        source_index,
        {},
        {row["source_id"]: row for row in retained},
    )
    assert not any(
        row.get("code") == "SOURCE_GRAPH_CYCLE" for row in result.failed_branches
    )
    for item in result.sources:
        assert item.get("parent_source_id") != item["source_id"]
    zhou = next(
        (
            item
            for item in result.sources
            if "9367723" in str(item.get("url") or "")
            or "zhou" in str(item.get("source_id") or "").lower()
        ),
        None,
    )
    assert zhou is not None
    if result.source_aliases.get(seed_id) == zhou["source_id"]:
        assert zhou["parent_source_id"] is None
    assert any("w3.org/TR/WCAG22" in str(item.get("url") or "") for item in result.sources)
