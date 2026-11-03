from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from research_swarm.x_harvest import (
    GROK_HARVEST_DISALLOWED_TOOLS,
    XHarvest,
    XHarvestRequest,
    batch_prompt,
    grok_harvest_command,
    hour_windows,
    normalize_fx_post,
    parse_batch_reply,
    window_query,
)

FIXTURES = Path(__file__).parent / "fixtures" / "harvest"
UTC = timezone.utc


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_hour_windows_are_newest_first_and_cover_the_range() -> None:
    windows = hour_windows(
        datetime(2026, 10, 27, 0, tzinfo=UTC), datetime(2026, 10, 27, 3, tzinfo=UTC)
    )

    assert [w.key for w in windows] == ["w20261027T02", "w20261027T01", "w20261027T00"]
    assert windows[0].start == datetime(2026, 10, 27, 2, tzinfo=UTC)
    assert windows[-1].end == datetime(2026, 10, 27, 1, tzinfo=UTC)


def test_hour_windows_clip_the_last_partial_window() -> None:
    windows = hour_windows(
        datetime(2026, 10, 27, 0, tzinfo=UTC),
        datetime(2026, 10, 27, 1, 30, tzinfo=UTC),
    )

    assert windows[0].start == datetime(2026, 10, 27, 1, tzinfo=UTC)
    assert windows[0].end == datetime(2026, 10, 27, 1, 30, tzinfo=UTC)


def test_window_query_uses_x_time_operators_and_max_id() -> None:
    window = hour_windows(
        datetime(2026, 10, 27, 8, tzinfo=UTC), datetime(2026, 10, 27, 9, tzinfo=UTC)
    )[0]

    assert window_query('"claude code"', window) == (
        '"claude code" since:2026-10-27_08:00:00_UTC until:2026-10-27_09:00:00_UTC'
    )
    assert window_query('"claude code"', window, max_id="2114975038227235124").endswith(
        " max_id:2114975038227235124"
    )


def test_batch_prompt_names_every_key_once() -> None:
    prompt = batch_prompt({"a": "q one", "b": "q two"})

    assert "- a: q one" in prompt
    assert "- b: q two" in prompt
    assert "x_keyword_search" in prompt


def test_parse_batch_reply_reads_fenced_json_and_drops_noise() -> None:
    text = (
        "Here you go:\n```json\n"
        '{"a": ["2114884479965929643", "not-an-id", 12], "b": [], "zzz": ["2114884598232666269"]}'
        "\n```"
    )

    assert parse_batch_reply(text, ["a", "b", "c"]) == {
        "a": ["2114884479965929643"],
        "b": [],
        "c": [],
    }


def test_parse_batch_reply_without_json_returns_empty_lists() -> None:
    assert parse_batch_reply("I will search now.", ["a"]) == {"a": []}


def test_normalize_fx_post_keeps_text_media_and_smallest_mp4() -> None:
    post = normalize_fx_post(_fixture("fx_video.json"))

    assert post is not None
    assert post["id"] == "2114884479965929643"
    assert post["url"].startswith("https://x.com/")
    assert post["created_at"].endswith("+00:00")
    assert post["author"]["screen_name"]
    assert post["metrics"]["likes"] >= 0
    video = [m for m in post["media"] if m["type"] == "video"][0]
    assert video["download_url"].endswith(".mp4?tag=29")
    assert "/470x270/" in video["download_url"]
    assert video["duration_seconds"] == pytest.approx(67, abs=1)


def test_normalize_fx_post_expands_links_and_keeps_the_quote() -> None:
    post = normalize_fx_post(_fixture("fx_link.json"))

    assert post is not None
    assert post["links"] == ["https://x.com/AGTPinsights/status/2114876473626743182"]
    assert post["quote"]["id"] == "2114876473626743182"


def test_normalize_fx_post_rejects_missing_posts() -> None:
    assert normalize_fx_post({"code": 404, "message": "NOT_FOUND"}) is None


def test_grok_command_keeps_native_x_search() -> None:
    command = grok_harvest_command("grok", "prompt")

    # --tools removes the native X search surface (#268); the harvest must never set it.
    assert "--tools" not in command
    assert "--disallowed-tools" in command
    denied = command[command.index("--disallowed-tools") + 1].split(",")
    assert "read_file" in denied
    assert set(denied) == set(GROK_HARVEST_DISALLOWED_TOOLS)


def test_grok_command_can_allow_read_file_for_images() -> None:
    command = grok_harvest_command("grok", "prompt", allow_read_file=True)

    denied = command[command.index("--disallowed-tools") + 1].split(",")
    assert "read_file" not in denied


class FakeSearch:
    """Returns scripted ids per window key, one list per call."""

    def __init__(self, script: dict[str, list[list[str]]]) -> None:
        self.script = {key: list(rows) for key, rows in script.items()}
        self.prompts: list[dict[str, str]] = []

    def __call__(self, queries: dict[str, str]) -> tuple[dict[str, list[str]], dict]:
        self.prompts.append(dict(queries))
        result = {}
        for key in queries:
            rows = self.script.get(key) or []
            result[key] = rows.pop(0) if rows else []
        return result, {"input_tokens": 100, "output_tokens": 10}


def _post(post_id: str, when: datetime) -> dict:
    return {
        "id": post_id,
        "url": f"https://x.com/someone/status/{post_id}",
        "created_at": when.isoformat(),
        "author": {"screen_name": "someone"},
        "text": "claude code",
        "links": [],
        "media": [],
        "quote": None,
        "metrics": {},
    }


def _request(**overrides: object) -> XHarvestRequest:
    values = {
        "query": '"claude code"',
        "since": datetime(2026, 10, 27, 0, tzinfo=UTC),
        "until": datetime(2026, 10, 27, 2, tzinfo=UTC),
        "max_searches": 50,
    }
    values.update(overrides)
    return XHarvestRequest(**values)  # type: ignore[arg-type]


def test_harvest_pages_each_window_until_it_runs_dry(tmp_path: Path) -> None:
    posts = {
        "105": _post("105", datetime(2026, 10, 27, 1, 50, tzinfo=UTC)),
        "104": _post("104", datetime(2026, 10, 27, 1, 40, tzinfo=UTC)),
        "103": _post("103", datetime(2026, 10, 27, 1, 10, tzinfo=UTC)),
        "005": _post("005", datetime(2026, 10, 27, 0, 30, tzinfo=UTC)),
    }
    search = FakeSearch(
        {
            "w20261027T01": [["105", "104"], ["103"], [], []],
            "w20261027T00": [["005"], [], []],
        }
    )
    harvest = XHarvest(tmp_path, _request(), search=search, fetch_post=posts.get)

    summary = harvest.run()

    assert summary["posts"] == 4
    assert summary["windows_done"] == 2
    saved = [json.loads(line) for line in (tmp_path / "posts.jsonl").read_text().splitlines()]
    assert sorted(p["id"] for p in saved) == ["005", "103", "104", "105"]
    second_query = search.prompts[1]["w20261027T01"]
    assert second_query.endswith("max_id:103")


def test_harvest_rejects_ids_outside_the_window_or_missing(tmp_path: Path) -> None:
    posts = {
        "105": _post("105", datetime(2026, 10, 27, 1, 50, tzinfo=UTC)),
        "999": _post("999", datetime(2026, 3, 2, 16, 0, tzinfo=UTC)),
    }
    search = FakeSearch({"w20261027T01": [["105", "999", "404"]], "w20261027T00": []})
    harvest = XHarvest(tmp_path, _request(), search=search, fetch_post=posts.get)

    summary = harvest.run()

    assert summary["posts"] == 1
    assert summary["rejected_outside_window"] == 1
    assert summary["rejected_not_found"] == 1


def test_harvest_stops_at_the_search_budget_and_resumes(tmp_path: Path) -> None:
    posts = {str(i): _post(str(i), datetime(2026, 10, 27, 1, 59 - i, tzinfo=UTC)) for i in range(1, 9)}
    script = {"w20261027T01": [[str(i)] for i in range(1, 9)], "w20261027T00": []}
    search = FakeSearch(script)

    first = XHarvest(tmp_path, _request(max_searches=3), search=search, fetch_post=posts.get).run()
    assert first["searches"] == 3
    assert first["status"] == "BUDGET_REACHED"

    resumed = XHarvest(tmp_path, _request(max_searches=50), search=search, fetch_post=posts.get).run()
    assert resumed["status"] == "COMPLETE"
    saved = [json.loads(line)["id"] for line in (tmp_path / "posts.jsonl").read_text().splitlines()]
    assert len(saved) == len(set(saved)) == 8


def test_harvest_refuses_to_resume_a_different_request(tmp_path: Path) -> None:
    XHarvest(tmp_path, _request(max_searches=1), search=FakeSearch({}), fetch_post=dict().get).run()

    with pytest.raises(ValueError, match="different request"):
        XHarvest(tmp_path, _request(query="other"), search=FakeSearch({}), fetch_post=dict().get)
