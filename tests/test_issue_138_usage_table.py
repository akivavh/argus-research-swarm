"""Issue #138: usage tables regenerate from sealed bytes, not unsigned receipts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.archive import RunArchive
from scripts.usage_table_from_sealed_runs import main as table_main


def _sealed_panel(
    root: Path,
    run_id: str,
    *,
    width: int,
    receipt_tokens: list[int | None],
    stdout_usages: list[dict[str, int]],
    claims: list[dict[str, str]],
    sources: list[dict[str, str]],
    synthesis_claims: list[dict[str, str]] | None,
) -> tuple[Path, str]:
    archive = RunArchive(root, run_id)
    archive.create(
        {
            "question": "design-laws audit of #49",
            "deliverable": "A cited width table.",
        }
    )
    members = [{"member_id": f"m{index}"} for index in range(1, width + 1)]
    archive.write_atomic(
        "roster.v1.json",
        {"topology": "PANEL", "members": members},
    )
    receipts = []
    for tokens in receipt_tokens:
        row: dict[str, object] = {"attempt_id": f"attempt-{len(receipts)+1}"}
        if tokens is not None:
            row["total_tokens"] = tokens
        receipts.append(row)
    archive.write_atomic(
        "final/run-receipt.v1.json",
        {
            "schema_version": "run-receipt.v1",
            "run_id": run_id,
            "roster_members": members,
            "provider_receipts": receipts,
            "contract_emitted": bool(synthesis_claims),
            "engine": {"commit": "fixture", "dirty": False},
        },
    )
    archive.write_atomic(
        "final/research-record.v1.json",
        {
            "run_id": run_id,
            "request": {
                "question": "design-laws audit of #49",
                "deliverable": "A cited width table.",
            },
            "claims": claims,
            "sources": sources,
            "evidence": [],
            "followups": [],
            "failed_branches": [],
            "coverage_manifest": {},
            "synthesis": (
                {"claims": synthesis_claims} if synthesis_claims is not None else None
            ),
            "contract_emitted": bool(synthesis_claims),
            "state": "COMPLETED",
        },
    )
    for index, usage in enumerate(stdout_usages, start=1):
        archive.write_atomic(
            f"provider/attempt-{index}/stdout.json",
            {"usage": usage},
        )
    sealed = archive.seal()
    assert sealed.valid, sealed.errors
    assert sealed.seal_sha256
    return archive.path, sealed.seal_sha256


def _argv(*pairs: tuple[Path, str], question: bool = False) -> list[str]:
    flag = "--question-run" if question else "--run"
    seal_flag = "--question-recorded-seal" if question else "--recorded-seal"
    argv: list[str] = ["--weekly-pool", "1000000"]
    for run_dir, digest in pairs:
        argv.extend([flag, str(run_dir), seal_flag, digest])
    return argv


def test_unsigned_receipt_is_not_summed_as_sealed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_dir = tmp_path / "rs_unsigned"
    (run_dir / "final").mkdir(parents=True)
    (run_dir / "final" / "run-receipt.v1.json").write_text(
        json.dumps(
            {
                "roster_members": [{"member_id": "a"}, {"member_id": "b"}],
                "provider_receipts": [{"total_tokens": 1000}, {"total_tokens": 2000}],
            }
        ),
        encoding="utf-8",
    )
    assert table_main(["--run", str(run_dir)]) == 2
    err = capsys.readouterr().err
    assert "recorded seal" in err.lower() or "unsealed" in err.lower()


def test_mutated_receipt_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_dir, digest = _sealed_panel(
        tmp_path,
        "rs_mutated",
        width=4,
        receipt_tokens=[1000],
        stdout_usages=[{"total_tokens": 1000, "cache_read_input_tokens": 100}],
        claims=[{"claim_id": "c1", "text": "one"}],
        sources=[
            {
                "source_id": "s1",
                "url": "https://example.com/a",
                "branch_id": "branch:roster:m1",
            }
        ],
        synthesis_claims=[{"claim_id": "c1"}],
    )
    receipt = run_dir / "final" / "run-receipt.v1.json"
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    payload["provider_receipts"][0]["total_tokens"] = 999999
    receipt.write_text(json.dumps(payload), encoding="utf-8")
    assert table_main(_argv((run_dir, digest))) == 2
    err = capsys.readouterr().err.lower()
    assert "hash mismatch" in err or "seal" in err


def test_corpus_table_columns_and_counts_from_sealed_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first, first_digest = _sealed_panel(
        tmp_path,
        "rs_width4",
        width=4,
        receipt_tokens=[1_000_000, 1_500_000],
        stdout_usages=[
            {
                "total_tokens": 2_000_000,
                "cache_read_input_tokens": 1_200_000,
                "input_tokens": 800_000,
                "output_tokens": 0,
            }
        ],
        claims=[{"claim_id": "c1", "text": "one"}],
        sources=[
            {
                "source_id": "s1",
                "url": "https://example.com/a",
                "branch_id": "branch:roster:m1",
                "discovered_by": ["m1"],
            }
        ],
        synthesis_claims=[{"claim_id": "c1"}],
    )
    second, second_digest = _sealed_panel(
        tmp_path,
        "rs_width4b",
        width=4,
        receipt_tokens=[3_000_000],
        stdout_usages=[
            {
                "total_tokens": 4_000_000,
                "cache_read_input_tokens": 2_000_000,
                "input_tokens": 2_000_000,
                "output_tokens": 0,
            }
        ],
        claims=[{"claim_id": "c2", "text": "two"}],
        sources=[
            {
                "source_id": "s2",
                "url": "https://example.com/b",
                "branch_id": "branch:roster:m1",
                "discovered_by": ["m1"],
            }
        ],
        synthesis_claims=[{"claim_id": "c2"}],
    )
    assert table_main(_argv((first, first_digest), (second, second_digest))) == 0
    out = capsys.readouterr().out
    assert "| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |" in out
    assert "| 4 | 2 | 3.0 M | 4.0 M |" in out
    assert "300.0 %" in out or "300%" in out
    assert "per lens" in out.lower()
    assert "cache" in out.lower()


def test_question_series_uses_discovered_by_exclusivity_and_does_not_treat_partial_as_exact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    complete, complete_digest = _sealed_panel(
        tmp_path,
        "rs_series16",
        width=16,
        receipt_tokens=[10_000_000],
        stdout_usages=[
            {
                "total_tokens": 10_000_000,
                "cache_read_input_tokens": 6_000_000,
                "input_tokens": 4_000_000,
                "output_tokens": 0,
            }
        ],
        claims=[
            {"claim_id": "c1", "text": "alpha"},
            {"claim_id": "c2", "text": "beta"},
        ],
        sources=[
            {
                "source_id": "s1",
                "url": "https://example.com/only-m1",
                "branch_id": "branch:roster:m1",
                "discovered_by": ["m1"],
            },
            {
                "source_id": "s2",
                "url": "https://example.com/only-m2",
                "branch_id": "branch:roster:m2",
                "discovered_by": ["m2"],
            },
            {
                "source_id": "s3",
                "url": "https://example.com/shared",
                "branch_id": "branch:roster:m1",
                "discovered_by": ["m1", "m2"],
            },
        ],
        synthesis_claims=[{"claim_id": "c1"}],
    )
    incomplete, incomplete_digest = _sealed_panel(
        tmp_path,
        "rs_series_incomplete",
        width=16,
        receipt_tokens=[None],
        stdout_usages=[],
        claims=[{"claim_id": "c9", "text": "missing usage"}],
        sources=[],
        synthesis_claims=None,
    )
    argv = _argv((complete, complete_digest), question=True)
    argv.extend(_argv((incomplete, incomplete_digest), question=True)[2:])
    assert table_main(argv) == 0
    captured = capsys.readouterr()
    out = captured.out
    assert "| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |" in out
    assert "| 16 | 10.0 M |" in out
    assert "| 1 |" in out
    assert "| 2 |" in out
    assert "0.1" in out
    assert "0.2" in out
    assert "incomplete" in (out + captured.err).lower()
    assert "4075" not in out.split("Historical")[0] if "Historical" in out else "4075" not in out
