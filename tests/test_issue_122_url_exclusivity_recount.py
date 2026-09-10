"""Pre-deduplication URL exclusivity recount (issue #122).

The sealed metric marks a URL exclusive when its surviving canonical node
carries one branch. Merge aliases the second member's node onto the first, so
a URL two lenses fetched still reads as exclusive. These fixtures build tiny
sealed run trees in ``tmp_path`` and pin the recount against that collapse.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.recount_url_exclusivity import (
    RecountError,
    canonical_measurement_url,
    main,
    recount_run,
)


def _attempt_id(member: str, ordinal: int = 1) -> str:
    return f"attempt:branch:roster:{member}:{ordinal}"


def _retrieval_event(attempt_id: str, source_id: str, url: str) -> dict[str, Any]:
    return {
        "schema_version": "runtime-event.v1",
        "event_type": "source_retrieved",
        "payload": {
            "attempt_id": attempt_id,
            "source_id": source_id,
            "artifact": {
                "url": url,
                "final_url": url,
                "original_url": url,
                "payload_kind": "host_http_response",
            },
        },
    }


def _alias_event(provider_source_id: str, surviving_source_id: str) -> dict[str, Any]:
    return {
        "schema_version": "runtime-event.v1",
        "event_type": "source_retrieved",
        "payload": {
            "source_id": surviving_source_id,
            "provider_source_id": provider_source_id,
            "artifact": {"path": "sources/canonical/x.txt", "sha256": "0" * 64},
            "promotion": "canonical_url_alias_upgrade",
        },
    }


def _local_event(source_id: str) -> dict[str, Any]:
    return {
        "schema_version": "runtime-event.v1",
        "event_type": "source_retrieved",
        "payload": {
            "source_id": source_id,
            "origin": "host_local_source",
            "artifact": {"path": "sources/local/canonical/a.txt", "sha256": "1" * 64},
            "source_sha256": "1" * 64,
            "captured_at": "2026-09-04T06:00:17.032347Z",
        },
    }


def _write_run(
    root: Path,
    *,
    members: list[str],
    events: list[dict[str, Any]],
    sources: list[dict[str, Any]] | None = None,
    source_aliases: dict[str, str] | None = None,
    attempts: list[dict[str, Any]] | None = None,
    run_id: str = "rs_fixture",
) -> Path:
    run_dir = root / run_id
    (run_dir / "final").mkdir(parents=True)
    (run_dir / "runtime").mkdir(parents=True)
    roster = {
        "schema_version": "roster.v1",
        "roster_id": "roster:fixture",
        "topology": "PANEL",
        "selection_mode": "CLIENT_SELECTED",
        "members": [{"member_id": member} for member in members],
    }
    (run_dir / "roster.v1.json").write_text(json.dumps(roster), encoding="utf-8")
    result = {
        "run_id": run_id,
        "selection_mode": "CLIENT_SELECTED",
        "roster_bindings": {
            f"branch:roster:{member}": {"member_id": member} for member in members
        },
        "attempts": attempts
        if attempts is not None
        else [
            {"attempt_id": _attempt_id(member), "branch_id": f"branch:roster:{member}"}
            for member in members
        ],
        "sources": sources or [],
        "source_aliases": source_aliases or {},
    }
    (run_dir / "final" / "controller-result.v1.json").write_text(
        json.dumps(result), encoding="utf-8"
    )
    (run_dir / "runtime" / "events.v1.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    return run_dir


def test_two_members_retrieving_one_url_make_it_shared_not_exclusive(tmp_path):
    url = "https://example.org/shared"
    run_dir = _write_run(
        tmp_path,
        members=["m1", "m2"],
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", url),
            _retrieval_event(_attempt_id("m2"), "source:b:1:s", url),
        ],
    )

    report = recount_run(run_dir)

    assert report["urls_with_attribution"] == 1
    assert report["n_web_exclusive"] == 0
    assert report["shared_urls"] == 1
    assert report["shared_url_detail"] == [{"url": url, "discovered_by": ["m1", "m2"]}]
    assert report["max_discovering_members"] == 2


def test_one_member_retrieving_a_url_makes_it_exclusive(tmp_path):
    run_dir = _write_run(
        tmp_path,
        members=["m1", "m2"],
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/one"),
            _retrieval_event(_attempt_id("m2"), "source:b:1:t", "https://example.org/two"),
        ],
    )

    report = recount_run(run_dir)

    assert report["urls_with_attribution"] == 2
    assert report["n_web_exclusive"] == 2
    assert report["shared_urls"] == 0
    assert report["shared_url_detail"] == []


def test_retrieval_without_member_attribution_is_counted_apart(tmp_path):
    orphan = "https://example.org/orphan"
    run_dir = _write_run(
        tmp_path,
        members=["m1"],
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/one"),
            {
                "schema_version": "runtime-event.v1",
                "event_type": "source_retrieved",
                "payload": {
                    "source_id": "source:seed:1",
                    "artifact": {"url": orphan, "final_url": orphan},
                },
            },
            _local_event("source:local:1:aaaa"),
        ],
    )

    report = recount_run(run_dir)

    assert report["urls_with_attribution"] == 1
    assert report["n_web_exclusive"] == 1
    assert report["urls_without_attribution"] == 1
    assert report["unattributed_urls"] == [orphan]
    assert report["events"]["source_retrieved"] == 3
    assert report["events"]["without_member"] == 2
    assert report["events"]["without_url"] == 1


def test_alias_upgrade_restores_the_member_the_merge_collapsed(tmp_path):
    url = "https://example.org/popular"
    run_dir = _write_run(
        tmp_path,
        members=["m1", "m2"],
        sources=[
            {"source_id": "source:seed:1", "url": url, "branch_id": "branch:roster:m1"}
        ],
        source_aliases={
            "source:attempt:branch:roster:m2:1:source:popular": "source:seed:1"
        },
        events=[
            _retrieval_event(_attempt_id("m1"), "source:seed:1", url),
            _alias_event(
                "source:attempt:branch:roster:m2:1:source:popular", "source:seed:1"
            ),
        ],
    )

    report = recount_run(run_dir)

    assert report["shared_urls"] == 1
    assert report["n_web_exclusive"] == 0
    assert report["shared_url_detail"][0]["discovered_by"] == ["m1", "m2"]
    assert report["post_dedup_n_web_exclusive"] == 1
    assert report["post_dedup_exclusive_but_shared"] == 1


def test_coverage_names_sealed_urls_with_no_retrieval_event(tmp_path):
    run_dir = _write_run(
        tmp_path,
        members=["m1"],
        sources=[
            {
                "source_id": "source:a:1:s",
                "url": "https://example.org/one",
                "branch_id": "branch:roster:m1",
            },
            {
                "source_id": "source:a:1:lead",
                "url": "https://example.org/lead",
                "branch_id": "branch:roster:m1",
            },
        ],
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/one")
        ],
    )

    report = recount_run(run_dir)

    assert report["sealed_unique_urls"] == 2
    assert report["sealed_urls_without_retrieval_event"] == 1
    assert report["attribution_coverage"] == pytest.approx(0.5)


def test_named_lenses_are_attributed_like_numbered_ones(tmp_path):
    url = "https://example.org/shared"
    run_dir = _write_run(
        tmp_path,
        members=["meta", "market"],
        events=[
            _retrieval_event(_attempt_id("meta"), "source:a:1:s", url),
            _retrieval_event(_attempt_id("market"), "source:b:1:s", url),
        ],
    )

    report = recount_run(run_dir)

    assert report["roster_width"] == 2
    assert report["shared_url_detail"][0]["discovered_by"] == ["market", "meta"]


def test_missing_journal_fails_clean(tmp_path):
    run_dir = _write_run(tmp_path, members=["m1"], events=[])
    (run_dir / "runtime" / "events.v1.jsonl").unlink()

    with pytest.raises(RecountError) as excinfo:
        recount_run(run_dir)

    assert "events.v1.jsonl" in str(excinfo.value)


def test_main_reports_a_missing_run_without_a_traceback(tmp_path, capsys):
    exit_code = main(["--run", str(tmp_path / "absent")])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "absent" in captured.err
    assert captured.out == ""


def test_main_writes_one_report_per_selected_run(tmp_path, capsys):
    _write_run(
        tmp_path,
        members=["m1"],
        run_id="rs_one",
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/one")
        ],
    )
    _write_run(
        tmp_path,
        members=["m1", "m2"],
        run_id="rs_two",
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/two"),
            _retrieval_event(_attempt_id("m2"), "source:b:1:s", "https://example.org/two"),
        ],
    )

    exit_code = main(
        ["--runs-dir", str(tmp_path), "--run-id", "rs_two", "--run-id", "rs_one"]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    payload = json.loads(captured.out)
    assert [row["run_id"] for row in payload["runs"]] == ["rs_two", "rs_one"]
    assert payload["runs"][0]["shared_urls"] == 1
    assert payload["runs"][1]["n_web_exclusive"] == 1


def test_main_does_not_write_inside_the_sealed_run(tmp_path):
    run_dir = _write_run(
        tmp_path,
        members=["m1"],
        events=[
            _retrieval_event(_attempt_id("m1"), "source:a:1:s", "https://example.org/one")
        ],
    )
    before = {
        path: path.stat().st_mtime_ns
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }

    assert main(["--run", str(run_dir)]) == 0

    after = {
        path: path.stat().st_mtime_ns
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }
    assert after == before


def test_measurement_url_matches_the_replay_normalization():
    from scripts.replay_sealed_run import _canon_url

    samples = [
        "https://Example.ORG/a/b/",
        "http://example.org/a?q=1#frag",
        "https://example.org",
        "https://example.org/a/b",
    ]
    assert [canonical_measurement_url(item) for item in samples] == [
        _canon_url(item) for item in samples
    ]
