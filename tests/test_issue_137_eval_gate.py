"""Issue #137: comparable expensive gate. RED then GREEN. No live provider."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from research_swarm.archive import RunArchive
from research_swarm.eval_gate import (
    EXIT_IMPROVED,
    EXIT_NOT_MEASURED,
    EXIT_REGRESSED,
    EXIT_UNCHANGED,
    SCHEMA,
    anchored_requests_equivalent,
    compare_metrics,
    expensive_gate_for_verdict,
    evaluate_reports,
    load_manifest,
    metrics_from_parts,
    request_fingerprint,
    requests_equivalent,
)
from research_swarm.self_loop import (
    measurement_for_paths,
    new_ledger,
    plan_next,
    record_turn,
)
from scripts.eval_frozen_manifest import evaluate as eval_manifest
from scripts.eval_frozen_manifest import main as eval_main


def _vector(
    *,
    emitted: bool = True,
    retained: int = 10,
    verified: int = 8,
    sources: int = 5,
    unique: int = 8,
) -> dict[str, object]:
    return {
        "contract_emitted": emitted,
        "retained_claims": retained,
        "verified_retained_claims": verified,
        "sources_retained": sources,
        "unique_propositions": unique,
    }


def test_compare_improved_unchanged_regressed_not_measured() -> None:
    baseline = _vector()
    assert compare_metrics(_vector(verified=9), baseline) == "improved"
    assert compare_metrics(_vector(), baseline) == "unchanged"
    assert compare_metrics(_vector(verified=7), baseline) == "regressed"
    assert compare_metrics(None, baseline) == "not_measured"
    assert compare_metrics(_vector(), None) == "not_measured"
    assert compare_metrics({"contract_emitted": True}, baseline) == "not_measured"


def test_unverified_retention_is_not_improved() -> None:
    baseline = _vector(retained=10, verified=8)
    assert compare_metrics(_vector(retained=40, verified=8), baseline) == "unchanged"
    assert compare_metrics(_vector(retained=40, verified=8, sources=99, unique=40), baseline) == "unchanged"


def test_dropping_contract_is_regressed_even_if_verified_rises() -> None:
    baseline = _vector(emitted=True, verified=8)
    assert compare_metrics(_vector(emitted=False, verified=20), baseline) == "regressed"


def test_contract_appearing_with_equal_verified_is_improved() -> None:
    baseline = _vector(emitted=False, verified=8)
    assert compare_metrics(_vector(emitted=True, verified=8), baseline) == "improved"


def _eligible_packet(claim_id: str, source_id: str, *, disposition: str = "adopt") -> dict[str, object]:
    return {
        "claim_id": claim_id,
        "source_id": source_id,
        "disposition": disposition,
        "authority": "primary_publisher",
        "temporal_state": "current",
        "citation": {"locator": "p.1", "quote": "quoted"},
        "retrieved": True,
        "source_says": True,
        "evidence_supports": True,
    }


def _material_source(source_id: str) -> dict[str, object]:
    return {
        "source_id": source_id,
        "kind": "material",
        "access_state": "retrieved",
        "url": f"https://example.com/{source_id}",
    }


def test_origin_labels_are_not_verified_without_eligible_packets() -> None:
    claims = [
        {"claim_id": "a", "verification_class": "x_verified_web", "disposition": "adopt"},
        {"claim_id": "b", "verification_class": "only_web", "disposition": "adopt"},
        {"claim_id": "c", "disposition": "adopt"},
        {"claim_id": "d", "disposition": "adopt"},
    ]
    evidence = [
        {
            "claim_id": "a",
            "source_id": "s-x",
            "disposition": "adopt",
            "authority": "none",
            "citation": None,
            "retrieved": False,
            "source_says": False,
            "evidence_supports": False,
        },
        _eligible_packet("b", "s-ok"),
        _eligible_packet("c", "s-ok"),
        _eligible_packet("d", "s-uncited-published-not"),
    ]
    sources = [
        {"source_id": "s-x", "kind": "lead", "access_state": "proposed"},
        _material_source("s-ok"),
        _material_source("s-uncited-published-not"),
        _material_source("s-orphan"),
    ]
    metrics = metrics_from_parts(
        contract_emitted=True,
        claims=claims,
        evidence=evidence,
        sources=sources,
        published_claim_ids=["a", "b"],
        unique_propositions=2,
    )
    assert metrics["retained_claims"] == 2
    assert metrics["verified_retained_claims"] == 1
    assert metrics["sources_retained"] == 2


def test_inequivalent_request_is_not_measured() -> None:
    left = {
        "question": "same",
        "deliverable": "A cited answer.",
        "selection_mode": "CLIENT_SELECTED",
        "seed_urls": ["https://A.example/x"],
        "local_sources": ["notes.md"],
    }
    right = {
        "question": "same",
        "deliverable": "A cited answer.",
        "selection_mode": "CLIENT_SELECTED",
        "seed_urls": ["https://b.example/x"],
        "local_sources": ["notes.md"],
    }
    roster = {
        "topology": "PANEL",
        "members": [
            {"member_id": "m1", "profile_id": "historian", "focus": "dates"},
            {"member_id": "m2", "profile_id": "code-reviewer", "focus": "apis"},
        ],
    }
    assert requests_equivalent(left, left, left_roster=roster, right_roster=roster) is True
    assert requests_equivalent(left, right, left_roster=roster, right_roster=roster) is False
    fingerprint = request_fingerprint(left, roster)
    assert fingerprint is not None
    assert fingerprint["width"] == 2
    assert fingerprint["topology"] == "PANEL"
    assert fingerprint["seed_urls"][0].startswith("https://a.example")
    assert fingerprint["deliverable"] == "A cited answer."
    same_profile = {
        "topology": "PANEL",
        "members": [
            {"member_id": "m1", "profile_id": "historian", "focus": "other dates"},
            {"member_id": "m2", "profile_id": "code-reviewer", "focus": "apis"},
        ],
    }
    assert requests_equivalent(left, left, left_roster=roster, right_roster=same_profile) is False


def test_evaluate_reports_fail_closed_when_one_run_missing() -> None:
    baseline = _vector()
    report = evaluate_reports(
        [
            {"run_id": "rs_a", "width": 16, "current": _vector(verified=9), "baseline": baseline},
            {"run_id": "rs_b", "width": 32, "current": None, "baseline": baseline},
        ]
    )
    assert report["verdict"] == "not_measured"
    assert report["exit_code"] == EXIT_NOT_MEASURED
    assert report["expensive_gate"] == "required_not_run"


def test_mixed_cells_regression_is_not_hidden_by_sums() -> None:
    report = evaluate_reports(
        [
            {
                "run_id": "rs_a",
                "width": 16,
                "current": _vector(verified=20, retained=22),
                "baseline": _vector(verified=8, retained=10),
            },
            {
                "run_id": "rs_b",
                "width": 32,
                "current": _vector(verified=3, retained=5),
                "baseline": _vector(verified=4, retained=6),
            },
        ]
    )
    assert report["per_run"][0]["verdict"] == "improved"
    assert report["per_run"][1]["verdict"] == "regressed"
    assert report["verdict"] == "regressed"
    assert report["exit_code"] == EXIT_REGRESSED
    assert report["aggregate"]["verified_retained_claims"] == 23


def test_evaluate_reports_aggregate_verified_sum() -> None:
    report = evaluate_reports(
        [
            {
                "run_id": "rs_a",
                "width": 16,
                "current": _vector(verified=9, retained=11),
                "baseline": _vector(verified=8, retained=10),
            },
            {
                "run_id": "rs_b",
                "width": 32,
                "current": _vector(verified=4, retained=6),
                "baseline": _vector(verified=4, retained=6),
            },
        ]
    )
    assert report["verdict"] == "improved"
    assert report["aggregate"]["verified_retained_claims"] == 13
    assert report["aggregate_baseline"]["verified_retained_claims"] == 12
    assert report["exit_code"] == EXIT_IMPROVED


def test_measurement_paths_offline_live_mix() -> None:
    assert measurement_for_paths(["research_swarm/contracts/compiler.py"]) == "offline"
    assert measurement_for_paths(["research_swarm/publication.py"]) == "offline"
    assert measurement_for_paths(["research_swarm/research_record.py"]) == "offline"
    assert measurement_for_paths(["research_swarm/proposition_identity.py"]) == "offline"
    assert measurement_for_paths(["research_swarm/controller.py"]) == "live"
    assert measurement_for_paths(["research_swarm/provider.py"]) == "live"
    assert measurement_for_paths(["research_swarm/service.py"]) == "live"
    assert measurement_for_paths(
        ["research_swarm/publication.py", "research_swarm/controller.py"]
    ) == "live"
    assert measurement_for_paths(["research_swarm/self_loop.py"]) == "none"
    assert measurement_for_paths(["research_swarm/eval_gate.py"]) == "none"
    assert measurement_for_paths(["tests/test_issue_137_eval_gate.py"]) == "none"
    assert measurement_for_paths(["docs/operating-model.md"]) == "none"


def test_plan_next_offline_fix_schedules_eval_not_live_canary() -> None:
    ledger = new_ledger(
        issues=[{"number": 137, "title": "eval", "body": "metric"}],
        max_turns=8,
        stagnation_k=2,
    )
    ledger = record_turn(
        ledger,
        issue=137,
        objective="fix publication",
        kind="fix",
        paths=["research_swarm/publication.py"],
        cheap_gate="pass",
        expensive_gate="required",
        measurement="offline",
    )
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.kind == "eval"
    assert decision.issue == 137


def test_plan_next_live_fix_still_schedules_canary() -> None:
    ledger = new_ledger(
        issues=[{"number": 137, "title": "eval", "body": "metric"}],
        max_turns=8,
        stagnation_k=2,
    )
    ledger = record_turn(
        ledger,
        issue=137,
        objective="fix controller",
        kind="fix",
        paths=["research_swarm/controller.py"],
        cheap_gate="pass",
        expensive_gate="required",
        measurement="live",
    )
    decision = plan_next(ledger)
    assert decision.kind == "canary"


def test_plan_next_regressed_is_failed_expensive_gate() -> None:
    assert expensive_gate_for_verdict("regressed") == "fail"
    ledger = new_ledger(
        issues=[{"number": 137, "title": "eval", "body": "metric"}],
        max_turns=8,
        stagnation_k=2,
    )
    fingerprint = "publication.py:omit-less"
    for _ in range(2):
        ledger = record_turn(
            ledger,
            issue=137,
            objective="try",
            kind="fix",
            paths=["research_swarm/publication.py"],
            cheap_gate="pass",
            expensive_gate="fail",
            hypothesis_fingerprint=fingerprint,
            verdict="regressed",
            measurement="offline",
        )
    decision = plan_next(ledger)
    assert decision.kind == "instrument"


def test_plan_next_unchanged_stagnation() -> None:
    ledger = new_ledger(
        issues=[{"number": 137, "title": "eval", "body": "metric"}],
        max_turns=8,
        stagnation_k=2,
    )
    for _ in range(2):
        ledger = record_turn(
            ledger,
            issue=137,
            objective="eval",
            kind="eval",
            paths=["research_swarm/publication.py"],
            cheap_gate="pass",
            expensive_gate="pass",
            verdict="unchanged",
            measurement="offline",
        )
    decision = plan_next(ledger)
    assert decision.action == "stop"
    assert decision.stop_reason == "stagnation"


def test_checked_in_manifest_has_16_32_64_and_no_claim_text() -> None:
    path = Path("scripts/data/eval_manifest.v1.json")
    payload = load_manifest(path)
    assert payload["schema"] == SCHEMA
    widths = sorted(int(row["width"]) for row in payload["runs"])
    assert widths == [16, 32, 64]
    run_ids = {row["run_id"] for row in payload["runs"]}
    assert "rs_01M1MZHEHAM0PN0MNSZJS29H5D" in run_ids
    assert "rs_01M1N2P5JWNDJDAY7XG05ES05W" in run_ids
    assert "rs_01M1NG1T7JYXH6XVRA5HPWSH73" in run_ids
    assert "rs_01M1PQ49DWKX93QMFKAW2DHCX2" not in run_ids
    dumped = path.read_text(encoding="utf-8")
    assert "claim_text" not in dumped
    assert '"claims"' not in dumped
    commit = str(payload["engine_commit"])
    assert len(commit) == 40
    assert commit.isalnum()
    assert commit == "7a9c64f7a2ae0607ddf113e16cef06b8aa7f5d57"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert commit != digest
    for row in payload["runs"]:
        baseline = row["baseline"]
        assert baseline["contract_emitted"] is True
        assert isinstance(baseline["verified_retained_claims"], int)
        assert baseline["verified_retained_claims"] >= 0
        assert baseline["retained_claims"] >= baseline["verified_retained_claims"]


def test_eval_script_exit_codes(tmp_path: Path) -> None:
    baseline = _vector(verified=8, retained=10)
    manifest = {
        "schema": SCHEMA,
        "engine_commit": "test",
        "runs": [
            {
                "run_id": "rs_01TEST00000000000000000000",
                "width": 4,
                "recorded_seal_sha256": "ab" * 32,
                "baseline": baseline,
            }
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    def improved(_entry: dict[str, object]) -> dict[str, object]:
        return _vector(verified=9, retained=11)

    report = eval_manifest(path, runs_dir=tmp_path, out_root=tmp_path / "out", measure_fn=improved)
    assert report["verdict"] == "improved"
    assert report["exit_code"] == EXIT_IMPROVED

    def same(_entry: dict[str, object]) -> dict[str, object]:
        return baseline

    unchanged = eval_manifest(path, runs_dir=tmp_path, out_root=tmp_path / "out", measure_fn=same)
    assert unchanged["verdict"] == "unchanged"
    assert unchanged["exit_code"] == EXIT_UNCHANGED

    def missing(_entry: dict[str, object]) -> None:
        return None

    unseen = eval_manifest(path, runs_dir=tmp_path, out_root=tmp_path / "out", measure_fn=missing)
    assert unseen["verdict"] == "not_measured"
    assert unseen["exit_code"] == EXIT_NOT_MEASURED

    def worse(_entry: dict[str, object]) -> dict[str, object]:
        return _vector(verified=1, retained=2)

    code = eval_main(
        [
            "--manifest",
            str(path),
            "--runs-dir",
            str(tmp_path),
            "--out",
            str(tmp_path / "out2"),
        ],
        measure_fn=worse,
    )
    assert code == EXIT_REGRESSED


def test_anchored_request_ignores_catalog_and_requires_same_focus(tmp_path: Path) -> None:
    def _seal(run_id: str, focus: str) -> tuple[Path, str]:
        archive = RunArchive(tmp_path, run_id)
        archive.create(
            {
                "question": "design-laws audit",
                "deliverable": "A cited width table.",
                "seed_urls": ["https://example.com/seed"],
                "local_sources": ["brief.md"],
                "selection_mode": "CLIENT_SELECTED",
            }
        )
        archive.write_atomic(
            "roster.v1.json",
            {
                "topology": "PANEL",
                "members": [
                    {"member_id": "m1", "profile_id": "historian", "focus": focus},
                    {"member_id": "m2", "profile_id": "code-reviewer", "focus": "apis"},
                ],
            },
        )
        sealed = archive.seal()
        assert sealed.valid, sealed.errors
        return archive.path, sealed.seal_sha256

    left_dir, left_seal = _seal("rs_01ANCHLEFT000000000000000", "dates")
    right_dir, right_seal = _seal("rs_01ANCHRIGHT00000000000000", "other dates")
    same_dir, same_seal = _seal("rs_01ANCHSAME000000000000000", "dates")
    assert anchored_requests_equivalent(left_dir, left_seal, same_dir, same_seal) is True
    assert anchored_requests_equivalent(left_dir, left_seal, right_dir, right_seal) is False
