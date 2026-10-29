from __future__ import annotations

from pathlib import Path

from research_swarm.youtube_harvest import YouTubeHarvest, pick_subtitle


def _tracks(*keys: str) -> dict:
    return {key: [{"ext": "vtt", "url": f"auto-{key}"}] for key in keys}


def test_dubbed_video_picks_the_spoken_language_not_the_first_orig_track() -> None:
    info = {
        "language": "es-US",
        "subtitles": {},
        "automatic_captions": _tracks("ar-orig", "ar", "en", "es", "en-orig", "pt-orig", "es-orig"),
    }

    assert pick_subtitle(info) == ("es-orig", "automatic", "auto-es-orig")


def test_region_tags_match_on_the_base_language_only() -> None:
    info = {
        "language": "en-US",
        "subtitles": {},
        "automatic_captions": _tracks("ar-orig", "es-US-orig", "pt-BR-orig", "en-orig"),
    }

    assert pick_subtitle(info) == ("en-orig", "automatic", "auto-en-orig")


def test_regional_orig_key_matches_a_plain_language() -> None:
    info = {"language": "pt", "subtitles": {}, "automatic_captions": _tracks("ar-orig", "pt-BR-orig")}

    assert pick_subtitle(info) == ("pt-BR-orig", "automatic", "auto-pt-BR-orig")


def test_no_match_among_several_orig_tracks_picks_nothing() -> None:
    for language in (None, "de"):
        info = {"language": language, "subtitles": {}, "automatic_captions": _tracks("ar-orig", "en-orig")}

        assert pick_subtitle(info) is None


def test_row_records_the_track_and_skips_a_dubbed_only_video(tmp_path: Path, monkeypatch) -> None:
    import research_swarm.youtube_harvest as module

    infos = {
        "https://www.youtube.com/watch?v=dubbed00001": {
            "id": "dubbed00001",
            "language": "es-US",
            "automatic_captions": _tracks("ar-orig", "es-orig"),
        },
        "https://www.youtube.com/watch?v=ambiguous01": {
            "id": "ambiguous01",
            "language": None,
            "automatic_captions": _tracks("ar-orig", "en-orig"),
        },
    }

    class FakeYDL:
        def extract_info(self, url: str, download: bool = False) -> dict:
            return infos[url]

    monkeypatch.setattr(module, "_ydl", lambda options: FakeYDL())
    monkeypatch.setattr(module, "_get_text", lambda url: "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhola " + url)
    harvest = YouTubeHarvest(tmp_path, pause_seconds=0)

    found = harvest.transcript("https://www.youtube.com/watch?v=dubbed00001")
    unclear = harvest.transcript("https://www.youtube.com/watch?v=ambiguous01")

    assert found["transcript_track"] == "es-orig"
    assert "transcript_file" not in unclear
    assert "own language" in unclear["skipped"]
