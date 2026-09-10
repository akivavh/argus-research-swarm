"""Minimal tests for scripts/replay_sealed_run.py (issue #85 restage path)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.controller import (
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
)
from scripts.replay_sealed_run import (
    measure_sources_and_claims,
    rebuild_premerge_ledger,
    replay_sealed_run,
    restage_attempt_outputs,
    sync_evidence_to_sources,
)
from tests.test_dynamic_controller import output, request
from tests.test_source_graph_issue85 import _attempt, _branch

FIXTURE = Path(__file__).parent / "fixtures" / "issue85_zhou_staged.json"


def _anchor_run_dir(run_dir: Path) -> str:
    from research_swarm.archive import CANONICALIZATION, canonical_json, sha256_bytes

    files = []
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file() or path.name in {"seal-manifest.v1.json", ".archive.lock"}:
            continue
        content = path.read_bytes()
        files.append(
            {
                "path": path.relative_to(run_dir).as_posix(),
                "size": len(content),
                "sha256": sha256_bytes(content),
            }
        )
    files.sort(key=lambda entry: entry["path"])
    body = {
        "schema_version": "seal-manifest.v1",
        "run_id": run_dir.name,
        "sealed_at": "2026-01-01T00:00:00Z",
        "canonicalization": CANONICALIZATION,
        "files": files,
    }
    digest = sha256_bytes(canonical_json(body))
    seal = dict(body)
    seal["seal_sha256"] = digest
    (run_dir / "seal-manifest.v1.json").write_bytes(canonical_json(seal) + b"\n")
    return digest


def _seed_row(source_id: str, url: str) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "parent_source_id": None,
        "kind": "lead",
        "url": url,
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


def test_sync_evidence_to_sources_rewrites_stale_scope() -> None:
    result = ControllerResult(
        run_id="run-scope-sync",
        request=request(mode="AUTO"),
        sources=[
            {
                "source_id": "source:seed:13",
                "scope": "about_the_world",
                "authority": "primary_publisher",
                "access_state": "retrieved",
            }
        ],
        evidence=[
            {
                "evidence_id": "evidence:1",
                "source_id": "source:seed:13",
                "scope": "about_source_content",
                "authority": "none",
                "retrieved": False,
            }
        ],
    )
    assert sync_evidence_to_sources(result) == 1
    packet = result.evidence[0]
    assert packet["scope"] == "about_the_world"
    assert packet["authority"] == "primary_publisher"
    assert packet["retrieved"] is True

    aliased = ControllerResult(
        run_id="run-scope-sync-alias",
        request=request(mode="AUTO"),
        sources=[
            {
                "source_id": "source:seed:13",
                "scope": "about_the_world",
                "authority": "primary_publisher",
                "access_state": "retrieved",
            }
        ],
        source_aliases={
            "source:attempt:branch:roster:m1:1:source:epmc:zhou-2022": "source:seed:13"
        },
        evidence=[
            {
                "evidence_id": "evidence:2",
                "source_id": "source:attempt:branch:roster:m1:1:source:epmc:zhou-2022",
                "scope": "about_source_content",
                "authority": "none",
                "retrieved": False,
                "citation": {
                    "source_id": "source:attempt:branch:roster:m1:1:source:epmc:zhou-2022"
                },
            }
        ],
    )
    assert sync_evidence_to_sources(aliased) == 1
    rewritten = aliased.evidence[0]
    assert rewritten["source_id"] == "source:seed:13"
    assert rewritten["scope"] == "about_the_world"
    assert rewritten["citation"]["source_id"] == "source:seed:13"


def test_rebuild_premerge_uses_request_seeds_not_sealed_set() -> None:
    """Sealed runs that aliased a popular URL drop that seed row (#85)."""

    seed_url = "https://www.mdpi.com/1660-4601/19/15/9251"
    other = "https://www.w3.org/TR/WCAG22/"
    result = ControllerResult(
        run_id="run-missing-seed-13",
        request=request(mode="AUTO", seed_urls=[other, seed_url]),
        selection_mode="CLIENT_SELECTED",
        created_at="2026-01-01T00:00:00+00:00",
        sources=[
            _seed_row("source:seed:1", other),
            {
                "source_id": "source:attempt:branch:roster:m4:1:source:web:zhou-pmc",
                "parent_source_id": "source:attempt:branch:roster:m4:1:source:web:zhou-pmc",
                "kind": "material",
                "url": seed_url,
                "declaration_kind": None,
                "branch_id": "branch:roster:m4",
            },
        ],
        claims=[{"claim_id": "claim:stale"}],
        source_aliases={"source:seed:2": "source:attempt:branch:roster:m4:1:source:web:zhou-pmc"},
        failed_branches=[
            {
                "branch_id": "branch:roster:m4",
                "attempt_id": "attempt:branch:roster:m4:1",
                "code": "SOURCE_GRAPH_CYCLE",
                "message": "cycle",
            },
            {
                "branch_id": "branch:roster:m2",
                "attempt_id": "attempt:branch:roster:m2:1",
                "code": "INITIAL_PHASE_EMPTY",
                "message": "ipe",
            },
        ],
        branches=[
            DynamicBranch(
                branch_id="branch:roster-root",
                parent_branch_id=None,
                capability="DISCOVERY",
                objective="root",
                source_ids=("source:seed:1",),
            ),
            _branch("m4", seed_id="source:seed:1"),
        ],
    )
    stats = rebuild_premerge_ledger(result, result.request)
    ids = [row["source_id"] for row in result.sources]
    assert ids == ["source:seed:1", "source:seed:2"]
    assert result.claims == []
    assert result.source_aliases == {}
    assert stats["seed_count"] == 2
    assert [row["code"] for row in result.failed_branches] == ["INITIAL_PHASE_EMPTY"]
    assert result.branches[1].source_ids == ("source:seed:1", "source:seed:2")


def test_rebuild_premerge_keeps_prior_source_rows() -> None:
    seed_url = "https://www.w3.org/TR/WCAG22/"
    prior_id = "source:attempt:branch:roster:m1:1:source:wcag22:sc-2.3.3"
    result = ControllerResult(
        run_id="run-keep-prior-source",
        request=request(mode="AUTO", seed_urls=[seed_url]),
        selection_mode="CLIENT_SELECTED",
        created_at="2026-01-01T00:00:00+00:00",
        sources=[
            _seed_row("source:seed:1", seed_url),
            {
                "source_id": prior_id,
                "parent_source_id": None,
                "kind": "material",
                "url": "https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html",
                "artifact_ref": None,
                "declaration_kind": "prior_source",
                "branch_id": None,
            },
        ],
        branches=[
            DynamicBranch(
                branch_id="branch:roster-root",
                parent_branch_id=None,
                capability="DISCOVERY",
                objective="root",
                source_ids=("source:seed:1", prior_id),
            )
        ],
    )
    stats = rebuild_premerge_ledger(result, result.request)
    ids = [row["source_id"] for row in result.sources]
    assert prior_id in ids
    assert "source:seed:1" in ids
    assert stats["prior_count"] == 1
    assert prior_id in result.branches[0].source_ids


def test_replay_restages_issue85_fixture_without_self_parent_or_cycle(
    tmp_path: Path,
) -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    seed_id = fixture["seed"]["source_id"]
    seed_url = fixture["seed"]["url"]
    request_payload = request(mode="AUTO", seed_urls=[seed_url])
    # Numbered seed in the fixture is source:seed:13. Pad the request so
    # rebuild_premerge_ledger mints that id from request.v1.json.
    seed_index = int(str(seed_id).rsplit(":", 1)[-1])
    padded = [f"https://example.test/pad-{i}" for i in range(1, seed_index)]
    padded.append(seed_url)
    request_payload["seed_urls"] = padded

    branches = [
        DynamicBranch(
            branch_id="branch:roster-root",
            parent_branch_id=None,
            capability="DISCOVERY",
            objective="root",
            status="STOPPED",
            source_ids=(seed_id,),
        )
    ]
    attempts: list[DynamicAttempt] = []
    attempt_outputs: dict[str, dict[str, Any]] = {}
    retained: list[dict[str, Any]] = []
    for member in fixture["members"]:
        member_id = str(member["branch_id"]).rsplit(":", 1)[-1]
        branches.append(_branch(member_id, seed_id=seed_id))
        attempt = _attempt(member_id)
        attempt.attempt_id = member["attempt_id"]
        attempt.branch_id = member["branch_id"]
        attempts.append(attempt)
        attempt_outputs[attempt.attempt_id] = output(
            sources=list(member["sources"]),
            claims=list(member["claims"]),
        )
        retained.extend(member.get("retained") or [])

    sealed = ControllerResult(
        run_id="run-issue85-replay",
        request=request_payload,
        selection_mode="CLIENT_SELECTED",
        created_at="2026-01-01T00:00:00+00:00",
        branches=branches,
        attempts=attempts,
        sources=[_seed_row("source:seed:1", padded[0])],
        retained_artifacts=retained,
        attempt_outputs=attempt_outputs,
        staged_results={},
        failed_branches=[
            {
                "branch_id": "branch:roster:m4",
                "attempt_id": "attempt:branch:roster:m4:1",
                "code": "SOURCE_GRAPH_CYCLE",
                "message": "self-parent",
            }
        ],
        state="COMPLETED",
    )
    run_dir = tmp_path / "run-issue85-replay"
    (run_dir / "runtime").mkdir(parents=True)
    (run_dir / "runtime" / "checkpoint.v1.json").write_text(
        json.dumps({"checkpoint": sealed.to_dict()}, ensure_ascii=False),
        encoding="utf-8",
    )
    (run_dir / "request.v1.json").write_text(
        json.dumps(request_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    recorded = _anchor_run_dir(run_dir)

    loaded = ControllerResult.from_sealed_payload(sealed.to_dict())
    rebuild_premerge_ledger(loaded, request_payload)
    assert any(row["source_id"] == seed_id for row in loaded.sources)
    staged = restage_attempt_outputs(loaded)
    assert staged == len(fixture["members"])
    assert loaded.staged_results

    report = replay_sealed_run(
        run_dir,
        verify_artifacts=False,
        recorded_seal_sha256=recorded,
    )
    assert report["self_parents"] == 0
    assert report["failed_branches"].get("SOURCE_GRAPH_CYCLE", 0) == 0
    assert report["n_claims_emitted"] >= 2
    assert "9367723" in " ".join(report["unique_urls"])
    assert any("w3.org/TR/WCAG22" in url for url in report["unique_urls"])
    assert (run_dir / "replay" / "metrics.json").is_file()


def test_measure_sources_and_claims_preserves_claims_basis(tmp_path: Path) -> None:
    result = ControllerResult(
        run_id="run-claims-basis-replay",
        request=request(),
        sources=[
            {
                "source_id": "source:page",
                "url": "https://example.com/verified-doc",
                "branch_id": "branch:roster:m1",
            }
        ],
        claims=[{"claim_id": "claim:1", "verification_class": "only_web"}],
        coverage_manifest={
            "sources_by_origin": {
                "x": {"supporting_claims": 0, "contradicting_claims": 0},
                "web": {"supporting_claims": 1, "contradicting_claims": 0},
                "local": {"supporting_claims": 0, "contradicting_claims": 0},
                "tool_calls": {"XSearch": 0, "WebSearch": 1, "WebFetch": 1},
                "claims_basis": "published_contract",
            }
        },
    )
    metrics = measure_sources_and_claims(result, synthesis_claims=1)
    origin = metrics["sources_by_origin"]
    assert origin["claims_basis"] == "published_contract"
    assert origin["web"]["supporting_claims"] == 1
    assert origin["tool_calls"]["WebFetch"] == 1

    dest = tmp_path / "replay"
    dest.mkdir()
    serialisable = {
        key: value
        for key, value in {"run_id": result.run_id, **metrics}.items()
        if key not in {"unique_urls", "exclusive_urls"}
    }
    serialisable["unique_urls"] = metrics["unique_urls"]
    serialisable["exclusive_urls"] = metrics["exclusive_urls"]
    published = dest / "metrics.json"
    published.write_text(
        json.dumps(serialisable, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    loaded = json.loads(published.read_text(encoding="utf-8"))
    assert loaded["sources_by_origin"]["claims_basis"] == "published_contract"
    assert loaded["sources_by_origin"]["web"]["supporting_claims"] == 1
