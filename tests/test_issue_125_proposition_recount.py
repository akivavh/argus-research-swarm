"""Issue #125: offline recount of claims as propositions, not observations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.recount_propositions import (
    NORMALIZATION_ID,
    load_sealed_record,
    main,
    normalize_claim_text,
    observation_disposition,
    proposition_key,
    recount_record,
    recount_run,
    render_markdown,
)


def _claim(
    claim_id: str,
    text: str,
    *,
    branch: str = "branch:roster:m1",
    claim_type: str = "material",
    temporal_scope: str = "not_time_sensitive",
) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "text": text,
        "claim_type": claim_type,
        "is_atomic": True,
        "owner_branch_id": branch,
        "parent_claim_id": None,
        "temporal_scope": temporal_scope,
    }


def _packet(
    claim_id: str,
    disposition: str,
    *,
    scope: str = "about_the_world",
    branch: str = "branch:roster:m1",
) -> dict[str, Any]:
    return {
        "evidence_id": f"evidence:{claim_id}",
        "claim_id": claim_id,
        "disposition": disposition,
        "scope": scope,
        "owner_branch_id": branch,
        "source_id": f"source:{claim_id}",
    }


def _write_sealed_run(
    root: Path,
    run_id: str,
    *,
    claims: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    epistemic: dict[str, str] | None = None,
    ledger_revisions: list[dict[str, Any]] | None = None,
    members: int = 2,
    topology: str = "PANEL",
    record_name: str = "research-record.v1.json",
) -> Path:
    run_dir = root / run_id
    (run_dir / "final").mkdir(parents=True)
    record: dict[str, Any] = {
        "schema_version": "research-record.v1",
        "run_id": run_id,
        "state": "COMPLETED",
        "selection_mode": "CLIENT_SELECTED",
        "claims": claims,
        "evidence": evidence,
        "ledger_revisions": ledger_revisions or [],
    }
    if epistemic is not None:
        record["epistemic"] = epistemic
    (run_dir / "final" / record_name).write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "roster.v1.json").write_text(
        json.dumps(
            {
                "schema_version": "roster.v1",
                "roster_id": f"roster:{run_id}",
                "topology": topology,
                "selection_mode": "CLIENT_SELECTED",
                "members": [
                    {"member_id": f"m{index + 1}"} for index in range(members)
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return run_dir


def _tree_state(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_same_text_same_scope_opposed_dispositions_is_one_contested_proposition(
    tmp_path: Path,
) -> None:
    claims = [
        _claim("claim:m1:1", "The rotation removes Ancient Box.", branch="branch:roster:m1"),
        _claim("claim:m2:1", "The rotation removes Ancient Box.", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt", branch="branch:roster:m1"),
        _packet("claim:m2:1", "reject", branch="branch:roster:m2"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_contested",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "reject"},
    )

    report = recount_run(run_dir)

    assert report["observations"] == 2
    assert report["unique_propositions"] == 1
    assert report["contested_propositions"] == 1
    assert report["observations_per_proposition"] == 2.0
    assert report["propositions_with_multiple_lenses"] == 1
    assert report["width"] == 2
    assert report["run_id"] == "rs_contested"
    assert report["normalization"] == NORMALIZATION_ID


def test_different_evidence_scope_splits_into_two_propositions(tmp_path: Path) -> None:
    claims = [
        _claim("claim:m1:1", "The rotation removes Ancient Box.", branch="branch:roster:m1"),
        _claim("claim:m2:1", "The rotation removes Ancient Box.", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt", scope="about_the_world"),
        _packet("claim:m2:1", "reject", scope="about_source_content"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_scope_split",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "reject"},
    )

    report = recount_run(run_dir)

    assert report["observations"] == 2
    assert report["unique_propositions"] == 2
    assert report["contested_propositions"] == 0
    assert report["observations_per_proposition"] == 1.0
    # Diagnostic only: dropping the scope part would have merged the two rows.
    assert report["unique_propositions_text_only"] == 1


def test_different_temporal_scope_splits_into_two_propositions(tmp_path: Path) -> None:
    claims = [
        _claim("claim:m1:1", "Deck X is tier one.", temporal_scope="current_snapshot"),
        _claim(
            "claim:m2:1",
            "Deck X is tier one.",
            branch="branch:roster:m2",
            temporal_scope="historical_snapshot",
        ),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt"),
        _packet("claim:m2:1", "reject"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_temporal_split",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "reject"},
    )

    report = recount_run(run_dir)

    assert report["unique_propositions"] == 2
    assert report["contested_propositions"] == 0


def test_whitespace_and_case_only_differences_collapse_to_one_proposition(
    tmp_path: Path,
) -> None:
    claims = [
        _claim("claim:m1:1", "  The Rotation   removes\tAncient Box. "),
        _claim("claim:m2:1", "the rotation removes ancient box.", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt"),
        _packet("claim:m2:1", "adopt"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_whitespace",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "adopt"},
    )

    report = recount_run(run_dir)

    assert report["observations"] == 2
    assert report["unique_propositions"] == 1
    assert report["contested_propositions"] == 0


def test_punctuation_difference_stays_two_propositions(tmp_path: Path) -> None:
    claims = [
        _claim("claim:m1:1", "The rotation removes Ancient Box."),
        _claim("claim:m2:1", "The rotation removes Ancient Box", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt"),
        _packet("claim:m2:1", "reject"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_punctuation",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "reject"},
    )

    report = recount_run(run_dir)

    assert report["unique_propositions"] == 2
    assert report["contested_propositions"] == 0


def test_blank_text_never_merges_with_another_observation(tmp_path: Path) -> None:
    claims = [
        _claim("claim:m1:1", "   "),
        _claim("claim:m2:1", "", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "unknown"),
        _packet("claim:m2:1", "unknown"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_blank",
        claims=claims,
        evidence=evidence,
        epistemic={"claim:m1:1": "unknown", "claim:m2:1": "unknown"},
    )

    report = recount_run(run_dir)

    assert report["observations"] == 2
    assert report["unique_propositions"] == 2


def test_normalize_claim_text_is_conservative() -> None:
    assert normalize_claim_text("  A   B\tC\n") == "a b c"
    assert normalize_claim_text("Ancient Box.") != normalize_claim_text("Ancient Box")
    assert normalize_claim_text("rotacion") != normalize_claim_text("rotación")


def test_proposition_key_carries_text_and_scope() -> None:
    claim = _claim("claim:m1:1", "A B")
    key = proposition_key(claim, [_packet("claim:m1:1", "adopt")])
    other = proposition_key(
        _claim("claim:m2:1", "a  b"), [_packet("claim:m2:1", "reject")]
    )
    assert key == other
    assert key[0] == "a b"


def test_disposition_falls_back_to_ledger_then_to_packets() -> None:
    packets = [_packet("claim:m1:1", "adopt"), _packet("claim:m1:1", "reject")]
    assert (
        observation_disposition(
            "claim:m1:1", epistemic={"claim:m1:1": "adopt"}, ledger_revisions=[], evidence_rows=[]
        )
        == "adopt"
    )
    assert (
        observation_disposition(
            "claim:m1:1",
            epistemic={},
            ledger_revisions=[
                {"claim_id": "claim:m1:1", "disposition": "adopt"},
                {"claim_id": "claim:m1:1", "disposition": "reject"},
            ],
            evidence_rows=packets,
        )
        == "reject"
    )
    assert (
        observation_disposition(
            "claim:m1:1", epistemic={}, ledger_revisions=[], evidence_rows=packets
        )
        == "unknown"
    )
    assert (
        observation_disposition(
            "claim:m1:1", epistemic={}, ledger_revisions=[], evidence_rows=[]
        )
        == "unknown"
    )


def test_recount_reads_controller_result_when_record_is_absent(tmp_path: Path) -> None:
    claims = [
        _claim("claim:m1:1", "One proposition."),
        _claim("claim:m2:1", "One proposition.", branch="branch:roster:m2"),
    ]
    evidence = [
        _packet("claim:m1:1", "adopt"),
        _packet("claim:m2:1", "reject"),
    ]
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_controller_only",
        claims=claims,
        evidence=evidence,
        ledger_revisions=[
            {"claim_id": "claim:m1:1", "disposition": "adopt"},
            {"claim_id": "claim:m2:1", "disposition": "reject"},
        ],
        record_name="controller-result.v1.json",
    )

    record, source_name = load_sealed_record(run_dir)
    assert source_name == "final/controller-result.v1.json"

    report = recount_run(run_dir)
    assert report["record_source"] == "final/controller-result.v1.json"
    assert report["unique_propositions"] == 1
    assert report["contested_propositions"] == 1
    assert record["run_id"] == "rs_controller_only"


def test_recount_record_reports_disposition_histogram() -> None:
    record = {
        "claims": [
            _claim("claim:m1:1", "A."),
            _claim("claim:m2:1", "A.", branch="branch:roster:m2"),
            _claim("claim:m3:1", "B.", branch="branch:roster:m3"),
        ],
        "evidence": [
            _packet("claim:m1:1", "adopt"),
            _packet("claim:m2:1", "unknown"),
            _packet("claim:m3:1", "followup_required"),
        ],
        "epistemic": {
            "claim:m1:1": "adopt",
            "claim:m2:1": "unknown",
            "claim:m3:1": "followup_required",
        },
    }

    report = recount_record(record)

    assert report["observations"] == 3
    assert report["unique_propositions"] == 2
    assert report["contested_propositions"] == 0
    assert report["dispositions"] == {
        "adopt": 1,
        "followup_required": 1,
        "unknown": 1,
    }
    assert report["max_observations_on_one_proposition"] == 2
    assert report["observations_per_proposition"] == 1.5


def test_recount_run_does_not_write_to_the_sealed_run(tmp_path: Path) -> None:
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_readonly",
        claims=[_claim("claim:m1:1", "A.")],
        evidence=[_packet("claim:m1:1", "adopt")],
        epistemic={"claim:m1:1": "adopt"},
    )
    before = _tree_state(run_dir)

    recount_run(run_dir)

    assert _tree_state(run_dir) == before


def test_main_prints_json_and_markdown(tmp_path: Path, capsys: Any) -> None:
    run_dir = _write_sealed_run(
        tmp_path,
        "rs_cli",
        claims=[
            _claim("claim:m1:1", "A."),
            _claim("claim:m2:1", "A.", branch="branch:roster:m2"),
        ],
        evidence=[
            _packet("claim:m1:1", "adopt"),
            _packet("claim:m2:1", "reject"),
        ],
        epistemic={"claim:m1:1": "adopt", "claim:m2:1": "reject"},
    )

    assert main([str(run_dir)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["normalization"] == NORMALIZATION_ID
    assert payload["runs"][0]["unique_propositions"] == 1
    assert payload["runs"][0]["contested_propositions"] == 1

    assert main([str(run_dir), "--format", "markdown"]) == 0
    table = capsys.readouterr().out
    assert "| width |" in table
    assert "rs_cli" in table


def test_render_markdown_marks_missing_widths() -> None:
    table = render_markdown([], widths=(16, 32))
    assert "no sealed run available" in table
