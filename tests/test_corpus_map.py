"""Issue #14: structural corpus map. Names and sizes only; never file bodies."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.corpus_map import map_corpus
from research_swarm.local_sources import MAX_LOCAL_SOURCE_TOTAL_BYTES
from research_swarm.cli import main


SENTINEL = "THIS-BODY-MUST-NOT-APPEAR-IN-THE-MAP"


def _write(path: Path, size: int, *, marker: str = SENTINEL) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (marker + "\n").encode("utf-8")
    if size < len(payload):
        path.write_bytes(b"x" * size)
        return
    path.write_bytes(payload + b"y" * (size - len(payload)))


def test_map_does_not_read_file_bodies(tmp_path: Path) -> None:
    _write(tmp_path / "secret.md", 64)
    mapped = map_corpus(tmp_path)
    dumped = json.dumps(mapped)
    assert SENTINEL not in dumped
    assert mapped["files"] == 1
    assert mapped["bytes"] == 64


def test_session_and_subagents_form_one_unit(tmp_path: Path) -> None:
    session = tmp_path / "01a8a0a6-190b-457b-be69-7f1d5f3d39d9.md"
    child = tmp_path / "01a8a0a6__subagents__agent-aaaa.md"
    _write(session, 100)
    _write(child, 40)
    mapped = map_corpus(tmp_path)
    units = mapped["units"]
    assert len(units) == 1
    unit = units[0]
    assert unit["weight_bytes"] == 140
    paths = {item["path"] for item in unit["files"]}
    assert paths == {session.name, child.name}
    assert unit["fits_ceiling"] is True


def test_turn_parts_stay_with_the_session(tmp_path: Path) -> None:
    p1 = tmp_path / "aa000000-0000-4000-8000-000000000001--p1.md"
    p2 = tmp_path / "aa000000-0000-4000-8000-000000000001--p2.md"
    _write(p1, 50)
    _write(p2, 60)
    mapped = map_corpus(tmp_path)
    assert len(mapped["units"]) == 1
    assert mapped["units"][0]["weight_bytes"] == 110


def test_orphan_subagents_with_the_same_prefix_stay_together(tmp_path: Path) -> None:
    a = tmp_path / "deadbeef__subagents__agent-one.md"
    b = tmp_path / "deadbeef__subagents__agent-two.md"
    _write(a, 10)
    _write(b, 15)
    mapped = map_corpus(tmp_path)
    assert len(mapped["units"]) == 1
    assert mapped["units"][0]["weight_bytes"] == 25


def test_unit_over_ceiling_is_visible_and_not_silently_split(tmp_path: Path) -> None:
    ceiling = 100
    huge = tmp_path / "bb000000-0000-4000-8000-000000000002.md"
    child = tmp_path / "bb000000__subagents__agent-x.md"
    small = tmp_path / "note.md"
    _write(huge, 80)
    _write(child, 40)
    _write(small, 10)
    mapped = map_corpus(tmp_path, ceiling_bytes=ceiling)
    over = mapped["over_ceiling"]
    assert len(over) == 1
    assert over[0]["weight_bytes"] == 120
    assert over[0]["excess_bytes"] == 20
    assert len(over[0]["files"]) == 2
    lot_files = {
        path
        for lot in mapped["proposed_lots"]
        for unit_id in lot["unit_ids"]
        for unit in mapped["units"]
        if unit["unit_id"] == unit_id
        for path in (item["path"] for item in unit["files"])
    }
    assert huge.name not in lot_files
    assert child.name not in lot_files
    assert small.name in lot_files
    assert all(lot["weight_bytes"] <= ceiling for lot in mapped["proposed_lots"])


def test_proposed_lots_are_data_not_a_sealed_run(tmp_path: Path) -> None:
    _write(tmp_path / "a.md", 10)
    _write(tmp_path / "b.md", 10)
    mapped = map_corpus(tmp_path, ceiling_bytes=15)
    assert mapped["schema_version"] == "corpus-map.v1"
    assert mapped["ceiling_bytes"] == 15
    # A caller can drop a unit from a lot without going through the mapper.
    mapped["proposed_lots"][0]["unit_ids"] = mapped["proposed_lots"][0]["unit_ids"][:1]
    assert isinstance(mapped["proposed_lots"][0]["unit_ids"], list)


def test_cli_map_corpus_prints_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path / "alone.md", 8)
    code = main(["map-corpus", str(tmp_path)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] == 1
    assert SENTINEL not in json.dumps(payload)


def _independent_corpus_totals(base: Path) -> tuple[int, int]:
    n_files = 0
    n_bytes = 0
    for path in base.rglob("*"):
        if path.is_file():
            n_files += 1
            n_bytes += path.stat().st_size
    return n_files, n_bytes


def test_real_corpus_surfaces_over_ceiling_units_without_splitting_them(
    tmp_path: Path,
) -> None:
    # Own the corpus so a clean checkout exercises the default worker ceiling.
    # Each session member fits alone; their causal unit must remain oversized.
    ceiling = MAX_LOCAL_SOURCE_TOTAL_BYTES
    session = "bb000000-0000-4000-8000-000000000002.md"
    child = "bb000000__subagents__agent-x.md"
    _write(tmp_path / "prs" / "_indice.json", ceiling + 1)
    _write(tmp_path / "sessions" / session, ceiling - 1)
    _write(tmp_path / "sessions" / child, 2)
    _write(tmp_path / "notes" / "small.md", 64)
    _write(tmp_path / "notes" / "empty.md", 0)

    mapped = map_corpus(tmp_path)
    files, nbytes = _independent_corpus_totals(tmp_path)
    assert mapped["ceiling_bytes"] == ceiling
    assert mapped["files"] == files
    assert mapped["bytes"] == nbytes
    assert len(mapped["over_ceiling"]) == 2
    assert all(
        unit["weight_bytes"] > mapped["ceiling_bytes"] for unit in mapped["over_ceiling"]
    )
    over_paths = {
        item["path"]
        for unit in mapped["over_ceiling"]
        for item in unit["files"]
    }
    assert over_paths == {"prs/_indice.json", f"sessions/{session}", f"sessions/{child}"}
    claude_sessions = [
        unit for unit in mapped["units"] if unit["kind"] == "claude_session"
    ]
    assert len(claude_sessions) == 1
    assert len(claude_sessions[0]["files"]) == 2
    assert claude_sessions[0]["weight_bytes"] == ceiling + 1
    assert claude_sessions[0]["excess_bytes"] == 1
    assert claude_sessions[0]["fits_ceiling"] is False
    proposed_ids = {
        unit_id for lot in mapped["proposed_lots"] for unit_id in lot["unit_ids"]
    }
    assert proposed_ids == {"file:notes/small.md", "file:notes/empty.md"}
    for lot in mapped["proposed_lots"]:
        assert lot["weight_bytes"] <= mapped["ceiling_bytes"]
        assert lot["fits_ceiling"] is True
    dumped = json.dumps(mapped)
    assert SENTINEL not in dumped
