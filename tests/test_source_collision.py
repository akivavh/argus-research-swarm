"""Issue #15: duplicate fetches must converge; real byte drift must be named.

Reproduces rs_01M13HHHCP8SVGVG9PSTYZEHK3: two WebFetch calls bound to the
same source_id with identical bytes aborted the merge and discarded a
completed sibling lens.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    artifact,
)
from tests.test_dynamic_controller import claim, output, source


SPARK_URL = "https://spark.apache.org/docs/latest/rdd-programming-guide.html"
SPARK_QUOTE = "Shared variables: broadcast variables and accumulators."


def _spark_envelope(*, second_text: str, claim_id: str = "spark-claim") -> dict:
    first = artifact("src:spark-rdd-guide", SPARK_URL, SPARK_QUOTE)
    second = artifact("src:spark-rdd-guide", SPARK_URL, second_text)
    return {
        "output": output(
            sources=[
                source(
                    "src:spark-rdd-guide",
                    SPARK_URL,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[
                claim(
                    claim_id,
                    "src:spark-rdd-guide",
                    SPARK_QUOTE,
                    SPARK_QUOTE,
                )
            ],
        ),
        "artifacts": [first, second],
        "num_turns": 2,
    }


def test_identical_duplicate_artifacts_converge(tmp_path: Path) -> None:
    """Same source_id, same bytes: the live run's actual failure mode."""

    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="identical-spark-dup",
        script={
            "branch:roster:librarian": [
                _spark_envelope(second_text=SPARK_QUOTE),
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/counter",
                    "The counter holds.",
                    source_id="counter",
                    claim_id="counter-claim",
                )
            ],
        },
        run_id="run-identical-spark-dup",
    )
    assert result.state == "COMPLETED"
    assert result.error is None or result.error.get("code") != "SOURCE_ID_COLLISION"
    spark_retained = [
        item
        for item in result.retained_artifacts
        if "spark-rdd-guide" in item["source_id"] and ":drift:" not in item["source_id"]
    ]
    assert len(spark_retained) == 1
    texts = [claim["text"] for claim in result.claims]
    assert SPARK_QUOTE in texts
    assert "The counter holds." in texts


def test_same_id_different_bytes_records_drift_without_aborting(
    tmp_path: Path,
) -> None:
    drifted = "Shared variables were rewritten between fetches."
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="spark-byte-drift",
        script={
            "branch:roster:librarian": [
                _spark_envelope(second_text=drifted),
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/ok",
                    "Sibling survived.",
                    source_id="ok",
                    claim_id="ok-claim",
                )
            ],
        },
        run_id="run-spark-byte-drift",
    )
    assert result.state == "COMPLETED"
    assert result.error is None or result.error.get("code") != "SOURCE_ID_COLLISION"
    drift_rows = [row for row in result.coverage if row.get("state") == "drift"]
    assert drift_rows, result.coverage
    assert any("spark-rdd-guide" in str(row.get("item_id")) for row in drift_rows)
    assert any("Sibling survived." in claim["text"] for claim in result.claims)
    assert any(SPARK_QUOTE in claim["text"] for claim in result.claims)
    drifted_retained = [
        item
        for item in result.retained_artifacts
        if ":drift:" in item["source_id"]
    ]
    assert len(drifted_retained) == 1
    first = next(
        item
        for item in result.retained_artifacts
        if "spark-rdd-guide" in item["source_id"] and ":drift:" not in item["source_id"]
    )
    assert first["raw_sha256"] != drifted_retained[0]["raw_sha256"]


def test_sibling_lens_is_kept_when_duplicate_fetch_used_to_abort(
    tmp_path: Path,
) -> None:
    """m-mas completed; m-rag's duplicate spark fetch used to fail the run."""

    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="preserve-sibling-on-dup",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.test/mas-doc",
                    "Mas finished forty claims worth of work.",
                    source_id="mas-doc",
                    claim_id="mas-claim",
                )
            ],
            "branch:roster:red-team": [
                _spark_envelope(second_text=SPARK_QUOTE, claim_id="rag-spark"),
            ],
        },
        run_id="run-preserve-sibling-on-dup",
    )
    assert result.state == "COMPLETED"
    texts = [claim["text"] for claim in result.claims]
    assert "Mas finished forty claims worth of work." in texts
    assert SPARK_QUOTE in texts
