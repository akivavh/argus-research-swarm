"""YouTube transcripts: search a topic or take given URLs, keep each full transcript.

Subtitles come first (a manual track, then the automatic captions in the video's
original language): they are free and exact. Only a video without them is
downloaded as audio and transcribed locally with faster-whisper. Asking YouTube
for several subtitle languages at once answered HTTP 429 on 2026-10-29, so one
track is fetched per video and requests are spaced.
"""

from __future__ import annotations

import html
import json
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .x_harvest import BROWSER_USER_AGENT, read_jsonl

_TAG = re.compile(r"<[^>]+>")
_SKIP = re.compile(r"^(WEBVTT|Kind:|Language:|NOTE\b|\d+$|\d{2}:\d{2}(?::\d{2})?\.\d{3}\s+-->)")


def vtt_to_text(vtt: str) -> str:
    """Plain text of a WebVTT track, with YouTube's rolling caption lines collapsed."""

    lines: list[str] = []
    for raw in vtt.splitlines():
        line = raw.strip()
        if not line or _SKIP.match(line):
            continue
        text = html.unescape(_TAG.sub("", line)).strip()
        # Auto captions repeat the previous line at the top of each cue.
        if text and text not in lines[-2:]:
            lines.append(text)
    return " ".join(lines)


def _vtt_url(tracks: Iterable[Mapping[str, Any]]) -> str | None:
    for track in tracks:
        if track.get("ext") == "vtt" and track.get("url"):
            return str(track["url"])
    return None


def _base_language(tag: str) -> str:
    return tag.split("-", 1)[0].lower()


def pick_subtitle(info: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """(language, "manual" | "automatic", url) of the best single VTT track."""

    original = _base_language(str(info.get("language") or ""))
    manual = info.get("subtitles") or {}
    automatic = info.get("automatic_captions") or {}
    manual_order = sorted(manual, key=lambda lang: (_base_language(lang) != original, lang))
    for lang in manual_order:
        url = _vtt_url(manual[lang])
        if url:
            return lang, "manual", url
    # Issue #281: auto-dubbed videos carry one "-orig" speech track per audio
    # dub (ar-orig first). Only the track in the video's own language counts;
    # a lone "-orig" track is the undubbed original.
    orig = [lang for lang in automatic if lang.endswith("-orig")]
    matching = [lang for lang in orig if _base_language(lang[: -len("-orig")]) == original]
    auto_order = matching if original else []
    if not auto_order and len(orig) == 1:
        auto_order = orig
    auto_order += [lang for lang in automatic if original and lang == str(info.get("language"))]
    for lang in auto_order:
        url = _vtt_url(automatic[lang])
        if url:
            return lang, "automatic", url
    return None


def _get_text(url: str, *, attempts: int = 4) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": BROWSER_USER_AGENT})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == attempts - 1:
                raise
            time.sleep(15 * 2**attempt)
    raise RuntimeError("unreachable")


class NoAudioError(Exception):
    """The file has no audio stream (muted clips and GIFs on X)."""


class WhisperTranscriber:
    """Local speech-to-text, opt-in only; the model loads on first use (CPU, int8)."""

    def __init__(self, model_size: str = "small") -> None:
        self.model_size = model_size
        self._model: Any = None

    def __call__(self, path: Path) -> dict[str, Any]:
        import av

        with av.open(str(path)) as container:
            if not container.streams.audio:
                raise NoAudioError("no audio stream")
        if self._model is None:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        segments, info = self._model.transcribe(str(path), vad_filter=True)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return {"text": text, "language": info.language, "duration_seconds": info.duration}


def _ydl(options: Mapping[str, Any]) -> Any:
    import yt_dlp

    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noprogress": True, **options})


class YouTubeHarvest:
    """Writes ``youtube/videos.jsonl`` and ``youtube/transcripts/<id>.txt`` under ``root``."""

    def __init__(
        self,
        root: Path,
        *,
        transcriber: Callable[[Path], Mapping[str, Any]] | None = None,
        max_audio_seconds: int = 2 * 3600,
        pause_seconds: float = 2.0,
    ) -> None:
        self.dir = root / "youtube"
        self.transcripts = self.dir / "transcripts"
        self.transcripts.mkdir(parents=True, exist_ok=True)
        self.transcriber = transcriber
        self.max_audio_seconds = max_audio_seconds
        self.pause_seconds = pause_seconds
        self.done = self._done_ids()

    def _done_ids(self) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in read_jsonl(self.dir / "videos.jsonl")}

    def search(self, query: str, max_videos: int) -> list[str]:
        info = _ydl({"extract_flat": "in_playlist"}).extract_info(
            f"ytsearch{max_videos}:{query}", download=False
        )
        return [
            f"https://www.youtube.com/watch?v={entry['id']}"
            for entry in (info or {}).get("entries") or []
            if entry and entry.get("id")
        ]

    def harvest(self, urls: Iterable[str]) -> dict[str, Any]:
        rows = [self.transcript(url) for url in urls]
        return {
            "videos": len(rows),
            "with_transcript": sum(1 for r in rows if r.get("transcript_file")),
            "by_source": {
                source: sum(1 for r in rows if r.get("transcript_source") == source)
                for source in ("manual", "automatic", "whisper")
            },
            "failed": [r["url"] for r in rows if r.get("error")],
        }

    def transcript(self, url: str) -> dict[str, Any]:
        """Full transcript row for one video; reuses a row already on disk."""

        try:
            info = _ydl({"skip_download": True}).extract_info(url, download=False)
        except Exception as exc:  # yt-dlp raises its own DownloadError family
            return {"id": None, "url": url, "error": str(exc)[:300]}
        video_id = str(info.get("id"))
        if video_id in self.done:
            return self.done[video_id]
        row: dict[str, Any] = {
            "id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "title": info.get("title"),
            "channel": info.get("channel") or info.get("uploader"),
            "upload_date": info.get("upload_date"),
            "duration_seconds": info.get("duration"),
            "view_count": info.get("view_count"),
            "language": info.get("language"),
            "description": info.get("description"),
        }
        try:
            text, source, track = self._text(url, info)
        except Exception as exc:
            row["error"] = str(exc)[:300]
            text, source, track = "", None, None
        if text:
            path = self.transcripts / f"{video_id}.txt"
            path.write_text(text, encoding="utf-8")
            row.update(
                transcript_source=source,
                transcript_track=track,
                transcript_file=str(path.relative_to(self.dir.parent)),
                chars=len(text),
            )
        elif "error" not in row:
            row["skipped"] = (
                "no platform transcript in the video's own language"
                if self.transcriber is None
                else "no speech found"
            )
        with (self.dir / "videos.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.done[video_id] = row
        time.sleep(self.pause_seconds)
        return row

    def _text(self, url: str, info: Mapping[str, Any]) -> tuple[str, str | None, str | None]:
        picked = pick_subtitle(info)
        if picked is not None:
            track, kind, track_url = picked
            return vtt_to_text(_get_text(track_url)), kind, track
        if self.transcriber is None:
            return "", None, None
        if (info.get("duration") or 0) > self.max_audio_seconds:
            raise RuntimeError(f"no subtitles and longer than {self.max_audio_seconds}s; skipped")
        with tempfile.TemporaryDirectory() as tmp:
            _ydl({"format": "bestaudio/best", "outtmpl": str(Path(tmp) / "%(id)s.%(ext)s")}).download([url])
            audio = next(Path(tmp).iterdir())
            return str(self.transcriber(audio).get("text") or ""), "whisper", None
