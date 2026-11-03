from __future__ import annotations

from pathlib import Path

import json

from research_swarm.media_harvest import (
    MediaHarvest,
    classify_link,
    export_corpus,
    parse_image_reply,
    youtube_id,
)
from research_swarm.x_harvest import read_jsonl
from research_swarm.youtube_harvest import pick_subtitle, vtt_to_text

FIXTURES = Path(__file__).parent / "fixtures" / "harvest"


def test_vtt_to_text_collapses_rolling_auto_captions() -> None:
    text = vtt_to_text((FIXTURES / "yt_auto.vtt").read_text(encoding="utf-8"))

    assert "Hooks let you run commands at different points in Claude code's life cycle." in text
    assert "<c>" not in text and "-->" not in text
    words = text.split()
    assert all(words[i : i + 6] != words[i + 6 : i + 12] for i in range(len(words) - 12))


def test_pick_subtitle_prefers_manual_original_language() -> None:
    info = {
        "language": "es",
        "subtitles": {"es": [{"ext": "vtt", "url": "manual-es"}]},
        "automatic_captions": {
            "es-orig": [{"ext": "vtt", "url": "auto-es"}],
            "en": [{"ext": "vtt", "url": "auto-en"}],
        },
    }

    assert pick_subtitle(info) == ("es", "manual", "manual-es")


def test_pick_subtitle_falls_back_to_original_auto_captions() -> None:
    info = {
        "language": None,
        "subtitles": {},
        "automatic_captions": {
            "de": [{"ext": "vtt", "url": "auto-de"}],
            "en-orig": [{"ext": "json3", "url": "x"}, {"ext": "vtt", "url": "auto-en-orig"}],
        },
    }

    assert pick_subtitle(info) == ("en-orig", "automatic", "auto-en-orig")


def test_pick_subtitle_returns_none_without_vtt() -> None:
    assert pick_subtitle({"subtitles": {}, "automatic_captions": {}}) is None


def test_classify_link() -> None:
    assert classify_link("https://x.com/a/status/1") == "x"
    assert classify_link("https://twitter.com/a/status/1") == "x"
    assert classify_link("https://youtu.be/IkaPHiMDazM") == "youtube"
    assert classify_link("https://www.youtube.com/watch?v=IkaPHiMDazM&t=3") == "youtube"
    assert classify_link("https://docs.anthropic.com/en/docs/claude-code/hooks") == "web"


def test_youtube_id() -> None:
    assert youtube_id("https://youtu.be/IkaPHiMDazM?si=x") == "IkaPHiMDazM"
    assert youtube_id("https://www.youtube.com/watch?v=IkaPHiMDazM&t=3") == "IkaPHiMDazM"
    assert youtube_id("https://www.youtube.com/shorts/IkaPHiMDazM") == "IkaPHiMDazM"
    assert youtube_id("https://example.com/watch?v=IkaPHiMDazM") is None


def test_parse_image_reply_maps_files() -> None:
    reply = (
        '```json\n{"1.jpg": {"text": "GEMINI 4 ARGON", "description": "A podcast card."},'
        ' "2.jpg": {"text": "", "description": "A chart."}}\n```'
    )

    parsed = parse_image_reply(reply, ["1.jpg", "2.jpg", "3.jpg"])

    assert parsed["1.jpg"] == {"text": "GEMINI 4 ARGON", "description": "A podcast card."}
    assert parsed["2.jpg"]["description"] == "A chart."
    assert "3.jpg" not in parsed


def _seed_post(root: Path) -> None:
    post = {
        "id": "10",
        "url": "https://x.com/a/status/10",
        "created_at": "2026-10-27T01:00:00+00:00",
        "author": {"screen_name": "a"},
        "text": "see the docs",
        "links": ["https://docs.example.org/hooks", "https://x.com/b/status/11", "https://youtu.be/IkaPHiMDazM"],
        "media": [
            {"type": "photo", "download_url": "https://pbs.twimg.com/media/p.jpg"},
            {"type": "video", "download_url": "https://video.twimg.com/v.mp4"},
        ],
        "quote": None,
        "metrics": {"likes": 3, "views": 40},
    }
    (root / "posts.jsonl").write_text(json.dumps(post) + "\n", encoding="utf-8")


class FakeYouTube:
    def __init__(self, root: Path) -> None:
        self.root = root

    def transcript(self, url: str) -> dict:
        (self.root / "youtube").mkdir(exist_ok=True)
        (self.root / "youtube" / "v.txt").write_text("video words", encoding="utf-8")
        return {"title": "Hooks", "transcript_file": "youtube/v.txt", "chars": 11}


def test_media_harvest_reads_photos_videos_and_links(tmp_path: Path) -> None:
    _seed_post(tmp_path)
    downloads: list[str] = []

    def fetch_file(url: str, target: Path) -> Path:
        downloads.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return target

    harvest = MediaHarvest(
        tmp_path,
        read_images=lambda files: {f: {"text": "TITLE", "description": "a slide"} for f in files},
        transcriber=lambda path: {"text": "spoken words", "language": "en"},
        youtube=FakeYouTube(tmp_path),  # type: ignore[arg-type]
        fetch_page=lambda url: {"final_url": url, "title": "Docs", "text": "page body", "media_type": "text/html"},
        fetch_post=lambda pid: {"id": pid, "author": {"screen_name": "b"}, "text": "linked post"},
        fetch_file=fetch_file,
    )

    summary = harvest.run()

    assert summary == {"media_ok": 2, "media_failed": 0, "links_ok": 3, "links_failed": 0}
    assert len(downloads) == 2
    assert harvest.run() == summary  # a rerun repeats nothing
    assert len(downloads) == 2
    corpus = export_corpus(tmp_path).read_text(encoding="utf-8")
    for expected in ("see the docs", "TITLE", "spoken words", "page body", "linked post", "Hooks"):
        assert expected in corpus
    # Downloads are temporary: only the extracted text stays on disk.
    assert not any((tmp_path / "media").rglob("*.*")) if (tmp_path / "media").exists() else True


def test_videos_are_not_downloaded_unless_transcription_is_asked(tmp_path: Path) -> None:
    _seed_post(tmp_path)
    downloads: list[str] = []

    def fetch_file(url: str, target: Path) -> Path:
        downloads.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return target

    harvest = MediaHarvest(
        tmp_path,
        read_images=lambda files: {f: {"text": "TITLE", "description": "a slide"} for f in files},
        youtube=FakeYouTube(tmp_path),  # type: ignore[arg-type]
        fetch_page=lambda url: {"final_url": url, "title": "Docs", "text": "page body", "media_type": "text/html"},
        fetch_post=lambda pid: {"id": pid, "author": {"screen_name": "b"}, "text": "linked post"},
        fetch_file=fetch_file,
    )

    harvest.run()

    assert downloads == ["https://pbs.twimg.com/media/p.jpg"]
    video = [r for r in read_jsonl(tmp_path / "media.jsonl") if r["type"] == "video"]
    assert video[0]["status"] == "skipped"
    assert "not downloaded" in video[0]["reason"]


def test_video_without_audio_is_recorded_as_such(tmp_path: Path) -> None:
    from research_swarm.youtube_harvest import NoAudioError

    _seed_post(tmp_path)

    def no_audio(path: Path) -> dict:
        raise NoAudioError("no audio stream")

    def fetch_file(url: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
        return target

    harvest = MediaHarvest(
        tmp_path,
        read_images=None,
        transcriber=no_audio,
        follow_links=False,
        fetch_file=fetch_file,
    )

    summary = harvest.run()

    video = [r for r in read_jsonl(tmp_path / "media.jsonl") if r["type"] == "video"]
    assert video[0]["status"] == "no_audio"
    assert summary["media_failed"] == 0


def test_jsonl_rows_survive_unicode_line_separators(tmp_path: Path) -> None:
    from research_swarm.x_harvest import read_jsonl

    # A real post (canary 2026-10-29) carried U+2028; str.splitlines() broke the row.
    path = tmp_path / "posts.jsonl"
    rows = [{"id": "1", "text": "line\u2028break"}, {"id": "2", "text": "plain"}]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    assert read_jsonl(path) == rows
    assert read_jsonl(tmp_path / "missing.jsonl") == []
