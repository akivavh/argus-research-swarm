"""What each harvested X post carries: photos, videos and links.

- Photos are read by Grok (``read_file`` sees images): every visible text
  verbatim plus a short description, several photos per call.
- Videos are downloaded at their smallest MP4 rendition and transcribed locally
  with faster-whisper; no paid service is involved.
- Links are followed: X posts through fxtwitter, YouTube videos through their
  transcript, everything else through Argus's guarded host fetch and kept as text.

Results go to ``media.jsonl`` and ``links.jsonl`` next to ``posts.jsonl``;
``corpus.md`` joins everything for reading or analysis. Every step skips what
is already on disk, so it can be rerun after a partial pass.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .grok_isolation import GrokIsolationContext
from .x_harvest import BROWSER_USER_AGENT, _json_object, fetch_fx_post, read_jsonl, run_grok
from .youtube_harvest import NoAudioError, YouTubeHarvest

MAX_MEDIA_BYTES = 500 * 1024 * 1024
IMAGES_PER_CALL = 4
_X_HOSTS = {"x.com", "twitter.com", "mobile.twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com"}
_YOUTUBE_HOSTS = {"youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").casefold()
    return host[4:] if host.startswith("www.") else host


def classify_link(url: str) -> str:
    host = _host(url)
    if host in _X_HOSTS:
        return "x"
    if host in _YOUTUBE_HOSTS:
        return "youtube"
    return "web"


def youtube_id(url: str) -> str | None:
    parts = urllib.parse.urlsplit(url)
    host = _host(url)
    if host == "youtu.be":
        candidate = parts.path.strip("/").split("/")[0]
    elif host in _YOUTUBE_HOSTS:
        query = urllib.parse.parse_qs(parts.query)
        segments = parts.path.strip("/").split("/")
        candidate = (query.get("v") or [""])[0] or (segments[1] if len(segments) > 1 and segments[0] in {"shorts", "live", "embed"} else "")
    else:
        return None
    return candidate if _YOUTUBE_ID.fullmatch(candidate) else None


def image_prompt(files: Sequence[str]) -> str:
    listed = "\n".join(f"- {name}" for name in files)
    return (
        "Open each image file below with read_file:\n"
        f"{listed}\n"
        "For each one, transcribe every piece of visible text verbatim (keep line breaks as \\n) "
        "and describe in one or two sentences what the image shows. Output only one JSON object "
        'mapping each file path to {"text": "...", "description": "..."}.'
    )


def parse_image_reply(text: str, files: Sequence[str]) -> dict[str, dict[str, str]]:
    payload = _json_object(text) or {}
    parsed: dict[str, dict[str, str]] = {}
    for name in files:
        row = payload.get(name)
        if isinstance(row, dict):
            parsed[name] = {
                "text": str(row.get("text") or ""),
                "description": str(row.get("description") or ""),
            }
    return parsed


class GrokImageReader:
    """Reads images under the context's cwd, a few per Grok call."""

    def __init__(self, context: GrokIsolationContext, *, model: str | None = None) -> None:
        self.context = context
        self.model = model

    def __call__(self, files: Sequence[str]) -> dict[str, dict[str, str]]:
        text, _ = run_grok(self.context, image_prompt(files), allow_read_file=True, model=self.model)
        return parse_image_reply(text, files)


def download(url: str, target: Path) -> Path:
    request = urllib.request.Request(url, headers={"User-Agent": BROWSER_USER_AGENT})
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as handle:
        total = 0
        while chunk := response.read(1 << 20):
            total += len(chunk)
            if total > MAX_MEDIA_BYTES:
                raise ValueError("media larger than the 500 MB cap")
            handle.write(chunk)
    return target


def fetch_page_text(url: str) -> dict[str, Any]:
    """Guarded host fetch (no private networks, checked redirects) reduced to text."""

    from .host_fetch import HostSourceFetcher
    from .provider import ProviderArtifact
    from .retention import canonicalise

    stub = ProviderArtifact(source_id="harvest-link", url=url, media_type="text/html", raw_bytes=b"", trace_verified=False)
    artifact = HostSourceFetcher(max_bytes=20 * 1024 * 1024)(stub)
    text = canonicalise(artifact.raw_bytes, artifact.media_type)
    title = re.search(rb"<title[^>]*>(.*?)</title>", artifact.raw_bytes[:200_000], re.I | re.S)
    return {
        "final_url": artifact.final_url or url,
        "media_type": artifact.media_type,
        "title": title.group(1).decode("utf-8", "replace").strip() if title else None,
        "text": text,
    }




def _discard(path: Path) -> None:
    """Media is read once and dropped: only the extracted text stays on disk."""

    path.unlink(missing_ok=True)
    if path.parent.is_dir() and not any(path.parent.iterdir()):
        path.parent.rmdir()


def _append(path: Path, row: Mapping[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


class MediaHarvest:
    def __init__(
        self,
        root: Path,
        *,
        read_images: Callable[[Sequence[str]], Mapping[str, Mapping[str, str]]] | None = None,
        transcriber: Callable[[Path], Mapping[str, Any]] | None = None,
        follow_links: bool = True,
        youtube: YouTubeHarvest | None = None,
        fetch_page: Callable[[str], Mapping[str, Any]] = fetch_page_text,
        fetch_post: Callable[[str], dict[str, Any] | None] = fetch_fx_post,
        fetch_file: Callable[[str, Path], Path] = download,
    ) -> None:
        self.root = root
        self.read_images = read_images
        self.transcriber = transcriber
        self.follow_links = follow_links
        self.youtube = youtube
        self.fetch_page = fetch_page
        self.fetch_post = fetch_post
        self.fetch_file = fetch_file
        self.media_log = root / "media.jsonl"
        self.links_log = root / "links.jsonl"
        self.pages = root / "pages"

    def run(self) -> dict[str, Any]:
        posts = read_jsonl(self.root / "posts.jsonl")
        # A skipped video is settled only while transcription stays off; opting in later picks it up.
        settled = {"ok", "no_audio"} | ({"skipped"} if self.transcriber is None else set())
        done_media = {(r["post_id"], r["index"]) for r in read_jsonl(self.media_log) if r.get("status") in settled}
        done_links = {(r["post_id"], r["url"]) for r in read_jsonl(self.links_log)}
        pending_photos: list[tuple[str, int, str]] = []
        for post in posts:
            for index, item in enumerate(post.get("media") or []):
                if (post["id"], index) in done_media:
                    continue
                photo = self._media(post["id"], index, item)
                if photo is not None:
                    pending_photos.append(photo)
            if self.follow_links:
                for url in post.get("links") or []:
                    if (post["id"], url) not in done_links:
                        self._link(post["id"], url)
        self._read_photos(pending_photos)
        media, links = read_jsonl(self.media_log), read_jsonl(self.links_log)
        return {
            "media_ok": sum(1 for r in media if r.get("status") == "ok"),
            "media_failed": sum(1 for r in media if r.get("status") not in {"ok", "skipped", "no_audio"}),
            "links_ok": sum(1 for r in links if r.get("status") == "ok"),
            "links_failed": sum(1 for r in links if r.get("status") != "ok"),
        }

    def _media(self, post_id: str, index: int, item: Mapping[str, Any]) -> tuple[str, int, str] | None:
        kind = str(item.get("type") or "")
        url = str(item.get("download_url") or "")
        suffix = ".jpg" if kind == "photo" else ".mp4"
        relative = f"media/{post_id}/{index}{suffix}"
        row: dict[str, Any] = {"post_id": post_id, "index": index, "type": kind, "url": url}
        if kind != "photo" and self.transcriber is None:
            # X publishes no transcript; local transcription is opt-in, so the file is never fetched.
            _append(self.media_log, {**row, "status": "skipped", "reason": "no platform transcript; not downloaded"})
            return None
        try:
            self.fetch_file(url, self.root / relative)
        except Exception as exc:
            _append(self.media_log, {**row, "status": "download_failed", "error": str(exc)[:300]})
            return None
        if kind == "photo":
            return post_id, index, relative
        try:
            result = self.transcriber(self.root / relative)
        except NoAudioError:
            _append(self.media_log, {**row, "status": "no_audio"})
            return None
        except Exception as exc:
            _append(self.media_log, {**row, "status": "transcribe_failed", "error": str(exc)[:300]})
            return None
        finally:
            _discard(self.root / relative)
        _append(self.media_log, {**row, "status": "ok", "transcript": result.get("text"), "language": result.get("language")})
        return None

    def _read_photos(self, photos: list[tuple[str, int, str]]) -> None:
        for start in range(0, len(photos), IMAGES_PER_CALL):
            chunk = photos[start : start + IMAGES_PER_CALL]
            read = self.read_images([f for _, _, f in chunk]) if self.read_images else {}
            for post_id, index, relative in chunk:
                found = read.get(relative)
                _discard(self.root / relative)
                row = {"post_id": post_id, "index": index, "type": "photo"}
                if self.read_images is None:
                    _append(self.media_log, {**row, "status": "ok", "text": None, "description": None})
                elif found is None:
                    _append(self.media_log, {**row, "status": "read_failed"})
                else:
                    _append(self.media_log, {**row, "status": "ok", **found})

    def _link(self, post_id: str, url: str) -> None:
        kind = classify_link(url)
        row: dict[str, Any] = {"post_id": post_id, "url": url, "kind": kind}
        try:
            if kind == "x":
                linked_id = urllib.parse.urlsplit(url).path.rstrip("/").split("/")[-1]
                linked = self.fetch_post(linked_id) if linked_id.isdigit() else None
                if linked is None:
                    raise ValueError("linked X post not found")
                row.update(status="ok", title=f"@{linked['author']['screen_name']}", text=linked["text"])
            elif kind == "youtube":
                if self.youtube is None:
                    raise ValueError("YouTube transcripts are off")
                video = self.youtube.transcript(url)
                if video.get("error") or not video.get("transcript_file"):
                    raise ValueError(video.get("error") or "no transcript")
                row.update(status="ok", title=video.get("title"), text_file=video["transcript_file"], chars=video.get("chars"))
            else:
                page = self.fetch_page(url)
                digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
                self.pages.mkdir(parents=True, exist_ok=True)
                (self.pages / f"{digest}.txt").write_text(page["text"], encoding="utf-8")
                row.update(
                    status="ok",
                    final_url=page.get("final_url"),
                    title=page.get("title"),
                    text_file=f"pages/{digest}.txt",
                    chars=len(page["text"]),
                )
        except Exception as exc:
            row.update(status="failed", error=str(exc)[:300])
        _append(self.links_log, row)


def _read(root: Path, relative: str | None, limit: int | None = None) -> str:
    if not relative:
        return ""
    text = (root / relative).read_text(encoding="utf-8", errors="replace")
    return text if limit is None or len(text) <= limit else text[:limit] + " […]"


def export_corpus(root: Path, *, page_chars: int = 4000) -> Path:
    """One Markdown file with every post and what it carries, newest first."""

    posts = sorted(read_jsonl(root / "posts.jsonl"), key=lambda p: p["created_at"], reverse=True)
    media: dict[str, list[dict[str, Any]]] = {}
    for row in read_jsonl(root / "media.jsonl"):
        if row.get("status") == "ok":
            media.setdefault(row["post_id"], []).append(row)
    links: dict[str, list[dict[str, Any]]] = {}
    for row in read_jsonl(root / "links.jsonl"):
        links.setdefault(row["post_id"], []).append(row)
    videos = read_jsonl(root / "youtube" / "videos.jsonl")
    out: list[str] = [f"# Corpus — {len(posts)} X posts, {len(videos)} YouTube videos\n"]
    for post in posts:
        metrics = post.get("metrics") or {}
        out.append(
            f"## @{post['author']['screen_name']} · {post['created_at']} · "
            f"{metrics.get('likes') or 0} likes · {metrics.get('views') or 0} views\n{post['url']}\n\n{post['text']}\n"
        )
        if post.get("quote"):
            out.append(f"> Quote ({post['quote'].get('url')}): {post['quote'].get('text')}\n")
        for item in sorted(media.get(post["id"], []), key=lambda r: r["index"]):
            if item["type"] == "photo" and (item.get("text") or item.get("description")):
                out.append(f"**Image {item['index']}** — {item.get('description')}\nText in image: {item.get('text')}\n")
            elif item.get("transcript"):
                out.append(f"**Video transcript** ({item.get('language')}): {item['transcript']}\n")
        for link in links.get(post["id"], []):
            if link.get("status") != "ok":
                out.append(f"- Link {link['url']} — not read ({link.get('error')})\n")
            elif link.get("text"):
                out.append(f"- Linked {link['kind']} {link['url']} ({link.get('title')}): {link['text']}\n")
            else:
                body = _read(root, link.get("text_file"), page_chars)
                out.append(f"- Linked {link['kind']} {link['url']} — {link.get('title')}\n\n{body}\n")
    if videos:
        out.append("# YouTube\n")
    for video in videos:
        out.append(
            f"## {video.get('title')} — {video.get('channel')} · {video.get('upload_date')} · {video['url']}\n"
            f"Transcript ({video.get('transcript_source')}):\n\n{_read(root, video.get('transcript_file'))}\n"
        )
    path = root / "corpus.md"
    path.write_text("\n".join(out), encoding="utf-8")
    return path
