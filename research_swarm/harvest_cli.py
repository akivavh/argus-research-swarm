"""``harvest-x`` and ``harvest-youtube``: collect a topic into a folder under ``<root>/harvests``.

The folder name derives from the request, so running the same command again
resumes where it stopped (a larger ``--max-searches`` continues a capped run).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def add_harvest_parsers(sub: Any) -> None:
    x = sub.add_parser(
        "harvest-x",
        help="collect every X post on a query hour by hour, with photos, videos and links",
    )
    x.add_argument("--query", required=True, help='X search query, e.g. "\\"claude code\\" lang:en"')
    x.add_argument("--since", required=True, type=_utc_datetime, help="UTC start, e.g. 2026-10-20 or 2026-10-20T06:00")
    x.add_argument("--until", required=True, type=_utc_datetime, help="UTC end (exclusive)")
    x.add_argument("--window-hours", type=int, default=1, help="window length; 1 found 11x more posts than none")
    x.add_argument("--max-searches", type=int, default=600, help="Grok X searches allowed in this run")
    x.add_argument("--harvest-id", help="folder name; default derives from the request")
    x.add_argument("--posts-only", action="store_true", help="skip photos, videos and links")
    x.add_argument(
        "--transcribe-videos",
        action="store_true",
        help="download X videos and transcribe them locally (off by default: X has no transcripts)",
    )
    x.add_argument("--whisper-model", default="small", help="faster-whisper model for --transcribe-videos")
    x.add_argument("--model", help="Grok model; default is the CLI default")

    y = sub.add_parser("harvest-youtube", help="full transcripts of YouTube videos found by a query or given by URL")
    y.add_argument("--query", help="YouTube search query")
    y.add_argument("--url", action="append", default=[], help="a video URL; repeatable")
    y.add_argument("--max-videos", type=int, default=20)
    y.add_argument("--harvest-id", help="folder name; default derives from the request")
    y.add_argument(
        "--whisper",
        action="store_true",
        help="transcribe the audio locally when a video has no YouTube transcript (off by default: skipped)",
    )
    y.add_argument("--whisper-model", default="small")


def _progress(summary: dict[str, Any]) -> None:
    print(
        f"searches={summary['searches']} posts={summary['posts']} "
        f"windows_done={summary['windows_done']}/{summary['windows_total']}",
        file=sys.stderr,
        flush=True,
    )


def run_harvest(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    from .media_harvest import GrokImageReader, MediaHarvest, export_corpus
    from .youtube_harvest import WhisperTranscriber, YouTubeHarvest

    if args.command == "harvest-youtube":
        if not args.query and not args.url:
            raise ValueError("harvest-youtube needs --query or --url")
        harvest_id = args.harvest_id or f"yt-{_short_hash(json.dumps([args.query, args.url]))}"
        folder = root / "harvests" / harvest_id
        youtube = YouTubeHarvest(
            folder, transcriber=WhisperTranscriber(args.whisper_model) if args.whisper else None
        )
        urls = list(args.url) + (youtube.search(args.query, args.max_videos) if args.query else [])
        summary = youtube.harvest(urls)
        return {"youtube": summary, "corpus": str(export_corpus(folder)), "root": str(folder)}

    from .x_harvest import GrokXSearch, XHarvest, XHarvestRequest, harvest_grok_context

    request = XHarvestRequest(
        query=args.query,
        since=args.since,
        until=args.until,
        window_hours=args.window_hours,
        max_searches=args.max_searches,
    )
    harvest_id = args.harvest_id or (
        f"x-{request.since:%Y%m%d%H}-{request.until:%Y%m%d%H}-{_short_hash(json.dumps(request.identity()))}"
    )
    folder = root / "harvests" / harvest_id
    folder.mkdir(parents=True, exist_ok=True)
    context = harvest_grok_context(folder)
    harvest = XHarvest(folder, request, search=GrokXSearch(context, model=args.model))
    result: dict[str, Any] = {"x": harvest.run(on_batch=_progress), "root": str(folder)}
    if not args.posts_only:
        transcriber = WhisperTranscriber(args.whisper_model) if args.transcribe_videos else None
        result["media"] = MediaHarvest(
            folder,
            read_images=GrokImageReader(context, model=args.model),
            transcriber=transcriber,
            youtube=YouTubeHarvest(folder),
        ).run()
    result["corpus"] = str(export_corpus(folder))
    return result
