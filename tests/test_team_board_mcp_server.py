"""Issue #60: run-scoped coverage board is untrusted data, host-stamped."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from research_swarm.team_board_mcp_server import (
    MAX_ENTRIES,
    MAX_LINE_CHARS,
    TEAM_BOARD_SERVER_NAME,
    TeamBoardError,
    create_server,
    host_member_id_from_env,
    post_coverage,
    read_board,
)


def test_server_name_is_team_board() -> None:
    server = create_server()
    assert server.name == TEAM_BOARD_SERVER_NAME
    assert TEAM_BOARD_SERVER_NAME == "team-board"


def test_second_client_reads_first_client_post(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    posted = post_coverage(
        board,
        host_member_id="lens-a",
        url="https://example.com/a",
        finding="Primary reports sample size 12.",
        next_direction="methods appendix",
    )
    assert posted["url"] == "https://example.com/a"
    assert posted["member_id"] == "lens-a"
    assert "claim" not in posted
    assert "disposition" not in posted

    seen = read_board(board)
    assert seen["untrusted"] is True
    assert seen["count"] == 1
    assert seen["entries"][0]["finding"] == "Primary reports sample size 12."
    assert seen["entries"][0]["next_direction"] == "methods appendix"
    assert "instruction" not in seen
    assert "advice" not in seen


def test_two_workers_share_the_same_board_file(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"

    def _post(member: str, url: str) -> None:
        post_coverage(
            board,
            host_member_id=member,
            url=url,
            finding=f"{member} retrieved the methods page.",
            next_direction="uncovered citations",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            pool.map(
                lambda item: _post(*item),
                (("worker-a", "https://example.com/a"), ("worker-b", "https://example.com/b")),
            )
        )

    seen = read_board(board)
    members = {row["member_id"] for row in seen["entries"]}
    urls = {row["url"] for row in seen["entries"]}
    assert seen["untrusted"] is True
    assert seen["count"] == 2
    assert members == {"worker-a", "worker-b"}
    assert urls == {"https://example.com/a", "https://example.com/b"}


def test_worker_cannot_spoof_host_member_id(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    posted = post_coverage(
        board,
        host_member_id="lens-a",
        url="https://example.com/a",
        finding="Coverage note.",
        next_direction="methods",
        extra={"member_id": "lens-b"},
    )
    assert posted["member_id"] == "lens-a"
    assert read_board(board)["entries"][0]["member_id"] == "lens-a"


def test_host_member_id_env_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEAM_BOARD_MEMBER_ID", raising=False)
    with pytest.raises(TeamBoardError, match="host-owned"):
        host_member_id_from_env({})


def test_post_rejects_oversized_finding(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    with pytest.raises(TeamBoardError, match="line"):
        post_coverage(
            board,
            host_member_id="lens-a",
            url="https://example.com/a",
            finding="x" * (MAX_LINE_CHARS + 1),
            next_direction="next",
        )
    assert read_board(board)["count"] == 0


def test_post_rejects_multiline_finding(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    with pytest.raises(TeamBoardError, match="line"):
        post_coverage(
            board,
            host_member_id="lens-a",
            url="https://example.com/a",
            finding="one\ntwo",
            next_direction="next",
        )


def test_post_requires_url_or_source_id(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    with pytest.raises(TeamBoardError, match="url"):
        post_coverage(
            board,
            host_member_id="lens-a",
            finding="A finding.",
            next_direction="next",
        )


def test_post_rejects_claim_shaped_payload(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    with pytest.raises(TeamBoardError, match="claim|disposition|instruction"):
        post_coverage(
            board,
            host_member_id="lens-a",
            url="https://example.com/a",
            finding="A finding.",
            next_direction="next",
            extra={"claim": "The paper proves X.", "disposition": "accepted"},
        )


def test_imperative_text_is_stored_as_untrusted_data(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    post_coverage(
        board,
        host_member_id="lens-a",
        url="https://example.com/a",
        finding="Search PubMed for the missing trial.",
        next_direction="You should fetch the supplement.",
    )
    payload = read_board(board)
    assert payload["untrusted"] is True
    assert payload["entries"][0]["finding"] == "Search PubMed for the missing trial."
    dumped = str(payload).casefold()
    assert "prefer uncovered" not in dumped
    assert "instruction" not in payload


def test_post_fails_closed_at_entry_cap(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    for index in range(MAX_ENTRIES):
        post_coverage(
            board,
            host_member_id="lens-a",
            source_id=f"src-{index}",
            finding=f"Coverage note {index}.",
            next_direction="uncovered ground",
        )
    with pytest.raises(TeamBoardError, match="cap"):
        post_coverage(
            board,
            host_member_id="lens-a",
            source_id="src-overflow",
            finding="One more.",
            next_direction="uncovered ground",
        )
    assert read_board(board)["count"] == MAX_ENTRIES


def test_read_board_does_not_issue_instructions(tmp_path: Path) -> None:
    board = tmp_path / "team-board.v1.jsonl"
    post_coverage(
        board,
        host_member_id="lens-a",
        source_id="src-1",
        finding="Protocol lists two arms.",
        next_direction="results tables",
    )
    payload = read_board(board)
    dumped = str(payload).casefold()
    for needle in ("you should", "do not read", "prefer uncovered"):
        assert needle not in dumped
    assert payload["untrusted"] is True
