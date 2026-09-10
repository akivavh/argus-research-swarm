"""Issue #122: record discovering members before aliasing.

Exclusive web URLs are those with exactly one discovering member. A URL two
lenses fetched is shared. Missing discovered_by is unknown, not exclusive.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.cli import main
from research_swarm.controller import ControllerResult
from research_swarm.source_origin import (
    source_is_single_origin,
    summarize_sources_by_origin,
    web_url_discovery_metrics,
)
from scripts.replay_sealed_run import measure_sources_and_claims
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_dynamic_controller import request
from tests.test_tool_policy_source_origin import _seal_receipt


SHARED_URL = "https://example.test/shared-doc"
SHARED_QUOTE = "Shared document body."
LEFT_URL = "https://example.test/left-only"
RIGHT_URL = "https://example.test/right-only"
BOTH_URL = "https://example.test/both-arms"


def test_two_members_fetching_same_url_record_discovered_by_and_are_not_exclusive(
    tmp_path: Path,
) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="discovered-by-shared",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    SHARED_URL,
                    SHARED_QUOTE,
                    source_id="lib-doc",
                    claim_id="lib-claim",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    SHARED_URL,
                    SHARED_QUOTE,
                    source_id="rt-doc",
                    claim_id="rt-claim",
                )
            ],
        },
        run_id="run-discovered-by-shared",
    )
    assert result.state == "COMPLETED", result.error
    nodes = [row for row in result.sources if row.get("url") == SHARED_URL]
    assert len(nodes) == 1, result.sources
    assert sorted(nodes[0].get("discovered_by") or []) == ["librarian", "red-team"]
    metrics = web_url_discovery_metrics(result.sources)
    assert metrics["n_web_exclusive"] == 0
    assert metrics["shared_urls"] == 1
    assert metrics["n_web_unique"] == 1
    assert result.coverage_manifest["n_web_exclusive"] == 0
    assert result.coverage_manifest["shared_urls"] == 1
    replay = measure_sources_and_claims(result, synthesis_claims=0)
    assert replay["n_web_exclusive"] == 0
    assert replay["shared_urls"] == 1


def test_one_member_fetching_a_url_is_exclusive(tmp_path: Path) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="discovered-by-exclusive",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    LEFT_URL,
                    "Left document.",
                    source_id="lib-doc",
                    claim_id="lib-claim",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    RIGHT_URL,
                    "Right document.",
                    source_id="rt-doc",
                    claim_id="rt-claim",
                )
            ],
        },
        run_id="run-discovered-by-exclusive",
    )
    assert result.state == "COMPLETED", result.error
    by_url = {row["url"]: row for row in result.sources if row.get("url")}
    assert by_url[LEFT_URL]["discovered_by"] == ["librarian"]
    assert by_url[RIGHT_URL]["discovered_by"] == ["red-team"]
    metrics = web_url_discovery_metrics(result.sources)
    assert metrics["n_web_exclusive"] == 2
    assert metrics["shared_urls"] == 0
    assert result.coverage_manifest["n_web_exclusive"] == 2
    assert result.coverage_manifest["shared_urls"] == 0


def test_unknown_discovered_by_is_not_counted_as_exclusive() -> None:
    metrics = web_url_discovery_metrics(
        [
            {
                "source_id": "attributed",
                "url": "https://example.com/one",
                "discovered_by": ["m1"],
            },
            {
                "source_id": "missing-field",
                "url": "https://example.com/unknown",
            },
            {
                "source_id": "empty",
                "url": "https://example.com/empty",
                "discovered_by": [],
            },
            {
                "source_id": "shared",
                "url": "https://example.com/shared",
                "discovered_by": ["m1", "m2"],
            },
        ]
    )
    assert metrics["n_web_unique"] == 4
    assert metrics["n_web_exclusive"] == 1
    assert metrics["shared_urls"] == 1
    assert metrics["exclusive_urls"] == ["https://example.com/one"]
    replay = measure_sources_and_claims(
        ControllerResult(
            run_id="run-unknown-discovery",
            request=request(),
            sources=[
                {
                    "source_id": "missing-field",
                    "url": "https://example.com/unknown",
                    "branch_id": "branch:roster:m1",
                }
            ],
        ),
        synthesis_claims=0,
    )
    assert replay["n_web_unique"] == 1
    assert replay["n_web_exclusive"] == 0
    assert replay["shared_urls"] == 0


def test_summarize_sources_by_origin_uses_single_origin_not_exclusive() -> None:
    mixed = {
        "source_id": "mixed",
        "url": "https://x.com/a/status/2",
        "observed_urls": [
            "https://x.com/a/status/2",
            "https://news.example.com/story",
        ],
        "access_state": "retrieved",
        "origin": "x",
    }
    assert source_is_single_origin(
        {
            "source_id": "x-only",
            "url": "https://x.com/a/status/1",
            "access_state": "retrieved",
            "origin": "x",
        }
    )
    assert not source_is_single_origin(mixed)
    summary = summarize_sources_by_origin(
        [
            {
                "source_id": "x-only",
                "url": "https://x.com/a/status/1",
                "access_state": "retrieved",
                "origin": "x",
            },
            mixed,
            {
                "source_id": "page",
                "url": "https://example.com/a",
                "access_state": "retrieved",
                "origin": "web",
            },
        ]
    )
    assert "exclusive" not in summary["x"]
    assert summary["x"]["single_origin"] == 1
    assert summary["web"]["single_origin"] == 1


def test_receipt_carries_discovery_metrics_and_single_origin(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "q", "deliverable": "d"},
        result_extra={
            "sources": [
                {
                    "source_id": "source-web",
                    "url": "https://example.com/a",
                    "access_state": "retrieved",
                    "origin": "web",
                    "discovered_by": ["librarian"],
                },
                {
                    "source_id": "source-shared",
                    "url": "https://example.com/shared",
                    "access_state": "retrieved",
                    "origin": "web",
                    "discovered_by": ["librarian", "red-team"],
                },
                {
                    "source_id": "source-unknown",
                    "url": "https://example.com/unknown",
                    "access_state": "retrieved",
                    "origin": "web",
                },
            ]
        },
    )
    assert receipt["n_web_exclusive"] == 1
    assert receipt["shared_urls"] == 1
    assert "exclusive" not in receipt["sources_by_origin"]["web"]
    assert "single_origin" in receipt["sources_by_origin"]["web"]


def test_audit_paired_run_sets_cross_arm_exclusivity(
    tmp_path: Path, capsys: Any
) -> None:
    left = _seal_receipt(
        tmp_path,
        request_body={"question": "left", "deliverable": "d"},
        result_extra={
            "sources": [
                {
                    "source_id": "left-only",
                    "url": LEFT_URL,
                    "access_state": "retrieved",
                    "discovered_by": ["librarian"],
                },
                {
                    "source_id": "both",
                    "url": BOTH_URL,
                    "access_state": "retrieved",
                    "discovered_by": ["librarian"],
                },
            ]
        },
        idempotency_key="paired-left",
    )
    right = _seal_receipt(
        tmp_path,
        request_body={"question": "right", "deliverable": "d"},
        result_extra={
            "sources": [
                {
                    "source_id": "right-only",
                    "url": RIGHT_URL,
                    "access_state": "retrieved",
                    "discovered_by": ["red-team"],
                },
                {
                    "source_id": "both",
                    "url": BOTH_URL,
                    "access_state": "retrieved",
                    "discovered_by": ["red-team"],
                },
            ]
        },
        idempotency_key="paired-right",
    )
    code = main(
        [
            "--root",
            str(tmp_path),
            "campaign",
            "audit-exclusivity",
            "--left",
            left["run_id"],
            "--right",
            right["run_id"],
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["schema_version"] == "paired-url-exclusivity.v1"
    assert payload["n_left_only"] == 1
    assert payload["n_right_only"] == 1
    assert payload["n_shared"] == 1
    assert payload["left_only"] == [LEFT_URL]
    assert payload["right_only"] == [RIGHT_URL]
    assert payload["shared"] == [BOTH_URL]
