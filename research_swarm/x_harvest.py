"""Bulk X harvest: hour-by-hour native Grok X search, every id checked on fxtwitter.

Grok's ``x_keyword_search`` returns at most 10 posts per call (its schema says
"max is 10") and the results never reach the host: only the ids the model
writes back do. Measured on 2026-10-29 with "claude code":

- paging back with ``max_id`` alone jumped from 2026-10-26 to 2026-03-02 after
  80 posts, so ``Latest`` is a selection, not a timeline;
- one-hour windows (``since:``/``until:``) gave 416 posts for one day where the
  plain walk gave 37;
- six window searches in one Grok call cost about 30 % less per search than one
  call per search, and none came back empty (half of the single calls did).

So the harvest slices the range into windows, pages each window with
``max_id`` until it runs dry twice, batches several windows per Grok call, and
keeps an id only when api.fxtwitter.com returns the post and its date falls in
the harvest range. Everything is appended to disk so a run can resume.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .grok_isolation import (
    GrokIsolationContext,
    default_auth_path,
    default_isolation_root,
    prepare_isolated_grok,
)

FX_STATUS_URL = "https://api.fxtwitter.com/i/status/{post_id}"
# pbs.twimg.com answers 403 to urllib's default agent.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
# Client tools Grok Build 1.0.46 loads by default. Disallowing them cuts the
# per-call input from ~24k to ~16k tokens; the native X search is a backend
# tool and stays. ``--tools`` must never be used: it removes X search (#268).
GROK_HARVEST_DISALLOWED_TOOLS = (
    "run_terminal_command",
    "read_file",
    "search_replace",
    "list_dir",
    "grep",
    "kill_command_or_subagent",
    "todo_write",
    "get_command_or_subagent_output",
    "spawn_subagent",
    "scheduler_create",
    "scheduler_delete",
    "scheduler_list",
    "monitor",
    "workflow",
    "enter_plan_mode",
    "exit_plan_mode",
    "ask_user_question",
    "send_feedback",
    "memory_search",
    "memory_get",
    "web_search",
    "web_fetch",
    "image_gen",
    "image_edit",
    "image_to_video",
    "reference_to_video",
    "write",
)
PAPER_SEARCH_MCP_DENY_ALL = "MCPTool(paper-search-mcp__*)"
DEFAULT_BATCH_SIZE = 6
EMPTY_STREAK_DONE = 2
_ID = re.compile(r"\d{1,20}")


@dataclass(frozen=True)
class Window:
    key: str
    start: datetime
    end: datetime


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def hour_windows(since: datetime, until: datetime, hours: int = 1) -> list[Window]:
    """Windows covering [since, until), newest first; the last one may be shorter."""

    start, stop = _utc(since), _utc(until)
    if stop <= start:
        raise ValueError("until must be after since")
    step = timedelta(hours=hours)
    windows = []
    while start < stop:
        end = min(start + step, stop)
        key = start.strftime("w%Y%m%dT%H") + (f"{start.minute:02d}" if start.minute else "")
        windows.append(Window(key, start, end))
        start = end
    return windows[::-1]


def _x_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d_%H:%M:%S_UTC")


def window_query(base: str, window: Window, max_id: str | None = None) -> str:
    query = f"{base} since:{_x_time(window.start)} until:{_x_time(window.end)}"
    return f"{query} max_id:{max_id}" if max_id else query


def batch_prompt(queries: Mapping[str, str]) -> str:
    lines = "\n".join(f"- {key}: {query}" for key, query in queries.items())
    return (
        f"Run x_keyword_search once for EACH query below (limit 10, mode Latest). "
        f"Make all {len(queries)} calls; do not skip any.\n{lines}\n"
        "Then output only one JSON object mapping each key to the array of post ids "
        '(strings) that its search returned, e.g. {"key": ["123", "456"]}. '
        "Use [] only when a search truly returned nothing. Never invent ids."
    )


def _json_object(text: str) -> dict[str, Any] | None:
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else None
    if candidate is None:
        first, last = text.find("{"), text.rfind("}")
        if first < 0 or last <= first:
            return None
        candidate = text[first : last + 1]
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Rows of a JSONL file. Splits on newline only: post text can carry U+2028."""

    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def parse_batch_reply(text: str, keys: Sequence[str]) -> dict[str, list[str]]:
    payload = _json_object(text) or {}
    result: dict[str, list[str]] = {}
    for key in keys:
        raw = payload.get(key)
        ids = [v for v in raw if isinstance(v, str) and _ID.fullmatch(v)] if isinstance(raw, list) else []
        result[key] = list(dict.fromkeys(ids))
    return result


def grok_harvest_command(
    executable: str,
    prompt: str,
    *,
    allow_read_file: bool = False,
    model: str | None = None,
    max_turns: int = 4,
) -> list[str]:
    denied = [t for t in GROK_HARVEST_DISALLOWED_TOOLS if not (allow_read_file and t == "read_file")]
    command = [executable, "--no-auto-update", "--no-memory", "--no-subagents", "--verbatim"]
    if model:
        command += ["--model", model]
    return command + [
        "-p",
        prompt,
        "--output-format",
        "json",
        "--max-turns",
        str(max_turns),
        "--always-approve",
        "--reasoning-effort",
        "low",
        "--disallowed-tools",
        ",".join(denied),
        "--deny",
        PAPER_SEARCH_MCP_DENY_ALL,
    ]


def harvest_grok_context(cwd: Path) -> GrokIsolationContext:
    """The same sealed Grok home the research runs use, with ``cwd`` as workspace."""

    root = os.environ.get("RESEARCH_SWARM_GROK_ISOLATION_ROOT")
    auth = os.environ.get("RESEARCH_SWARM_GROK_AUTH_PATH")
    return prepare_isolated_grok(
        root=Path(root) if root else default_isolation_root(),
        cwd=cwd,
        auth_path=Path(auth) if auth else default_auth_path(),
    )


def run_grok(
    context: GrokIsolationContext,
    prompt: str,
    *,
    allow_read_file: bool = False,
    model: str | None = None,
    timeout_seconds: int = 900,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, dict[str, Any]]:
    """Run one headless Grok turn; return its final text and usage (empty on failure)."""

    command = grok_harvest_command(
        str(context.executable), prompt, allow_read_file=allow_read_file, model=model
    )
    try:
        completed = runner(
            command,
            cwd=context.cwd,
            env=context.child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return "", {}
    try:
        payload = json.loads(completed.stdout or "")
    except json.JSONDecodeError:
        return "", {}
    if not isinstance(payload, dict):
        return "", {}
    text = payload.get("text") or payload.get("result") or ""
    return str(text), dict(payload.get("usage") or {})


class GrokXSearch:
    """Runs a batch of window searches in one sealed Grok call."""

    def __init__(self, context: GrokIsolationContext, *, model: str | None = None) -> None:
        self.context = context
        self.model = model

    def __call__(self, queries: Mapping[str, str]) -> tuple[dict[str, list[str]], dict[str, Any]]:
        text, usage = run_grok(self.context, batch_prompt(queries), model=self.model)
        return parse_batch_reply(text, list(queries)), usage


def _media_rows(media: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for photo in media.get("photos") or []:
        url = str(photo.get("url") or "")
        if url:
            rows.append({"type": "photo", "url": url, "download_url": url})
    for video in media.get("videos") or []:
        variants = [
            v
            for v in video.get("variants") or []
            if v.get("content_type") == "video/mp4" and v.get("url")
        ]
        # The smallest rendition carries the same audio track for transcription.
        smallest = min(variants, key=lambda v: int(v.get("bitrate") or 0), default=None)
        rows.append(
            {
                "type": str(video.get("type") or "video"),
                "url": str(video.get("url") or ""),
                "download_url": str((smallest or video).get("url") or ""),
                "duration_seconds": float(video.get("duration") or 0),
                "thumbnail_url": video.get("thumbnail_url"),
            }
        )
    return rows


def normalize_fx_post(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    tweet = payload.get("tweet")
    if payload.get("code") != 200 or not isinstance(tweet, dict) or not tweet.get("id"):
        return None
    facets = ((tweet.get("raw_text") or {}).get("facets")) or []
    links = [
        str(f.get("replacement") or f.get("original"))
        for f in facets
        if f.get("type") == "url" and (f.get("replacement") or f.get("original"))
    ]
    quote = tweet.get("quote")
    author = tweet.get("author") or {}
    stamp = tweet.get("created_timestamp")
    created = (
        datetime.fromtimestamp(int(stamp), timezone.utc).isoformat()
        if stamp
        else datetime.strptime(str(tweet.get("created_at")), "%a %b %d %H:%M:%S %z %Y").isoformat()
    )
    return {
        "id": str(tweet["id"]),
        "url": str(tweet.get("url") or ""),
        "created_at": created,
        "lang": tweet.get("lang"),
        "author": {
            "screen_name": author.get("screen_name"),
            "name": author.get("name"),
            "id": author.get("id"),
            "followers": author.get("followers"),
        },
        "text": str(tweet.get("text") or ""),
        "links": list(dict.fromkeys(links)),
        "media": _media_rows(tweet.get("media") or {}),
        "quote": (
            {"id": str(quote.get("id")), "url": quote.get("url"), "text": quote.get("text")}
            if isinstance(quote, dict) and quote.get("id")
            else None
        ),
        "article": tweet.get("article"),
        "replying_to": tweet.get("replying_to"),
        "replying_to_status": tweet.get("replying_to_status"),
        "metrics": {
            key: tweet.get(key)
            for key in ("likes", "retweets", "replies", "quotes", "views", "bookmarks")
        },
    }


class PostFetchError(RuntimeError):
    """fxtwitter could not be reached; the id is neither kept nor rejected."""


def fetch_fx_post(post_id: str, *, attempts: int = 3) -> dict[str, Any] | None:
    request = urllib.request.Request(
        FX_STATUS_URL.format(post_id=post_id), headers={"User-Agent": BROWSER_USER_AGENT}
    )
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return normalize_fx_post(json.load(response))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(2 * (attempt + 1))
    raise PostFetchError(f"fxtwitter unreachable for {post_id}")


@dataclass(frozen=True)
class XHarvestRequest:
    query: str
    since: datetime
    until: datetime
    window_hours: int = 1
    max_searches: int = 600
    batch_size: int = DEFAULT_BATCH_SIZE

    def identity(self) -> dict[str, Any]:
        """What a resumed harvest must match; the budget may grow between runs."""

        return {
            "query": self.query,
            "since": _utc(self.since).isoformat(),
            "until": _utc(self.until).isoformat(),
            "window_hours": self.window_hours,
        }


def _write_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def _append(path: Path, row: Mapping[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


@dataclass
class _Counters:
    searches: int = 0
    grok_calls: int = 0
    rejected_not_found: int = 0
    rejected_outside_window: int = 0
    fetch_failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    rejected: list[str] = field(default_factory=list)


class XHarvest:
    """Resumable harvest rooted in one directory.

    Files: ``manifest.json`` (request), ``state.json`` (cursors and counters),
    ``posts.jsonl`` (one verified post per line) and ``calls.jsonl`` (one row
    per window search).
    """

    def __init__(
        self,
        root: Path,
        request: XHarvestRequest,
        *,
        search: Callable[[Mapping[str, str]], tuple[dict[str, list[str]], dict[str, Any]]],
        fetch_post: Callable[[str], dict[str, Any] | None] = fetch_fx_post,
    ) -> None:
        self.root = root
        self.request = request
        self.search = search
        self.fetch_post = fetch_post
        self.windows = hour_windows(request.since, request.until, request.window_hours)
        root.mkdir(parents=True, exist_ok=True)
        manifest = root / "manifest.json"
        if manifest.exists():
            stored = json.loads(manifest.read_text(encoding="utf-8")).get("request")
            if stored != request.identity():
                raise ValueError(f"{root} already holds a different request: {stored}")
        else:
            _write_json(manifest, {"kind": "x-harvest", "request": request.identity()})
        self.state = self._load_state()
        self.seen = self._load_seen()

    def _load_state(self) -> dict[str, Any]:
        path = self.root / "state.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {
            "cursors": {
                w.key: {"max_id": None, "empty_streak": 0, "done": False, "found": 0}
                for w in self.windows
            },
            "counters": vars(_Counters()),
        }

    def _load_seen(self) -> set[str]:
        return {row["id"] for row in read_jsonl(self.root / "posts.jsonl")}

    def _save_state(self) -> None:
        _write_json(self.root / "state.json", self.state)

    def _accept(self, window: Window, ids: list[str], counters: dict[str, Any]) -> list[str]:
        """Fetch new ids; save those in the harvest range; return those in ``window``."""

        start, end = _utc(self.request.since), _utc(self.request.until)
        rejected = set(counters["rejected"])
        in_window: list[str] = []
        for post_id in ids:
            if post_id in self.seen or post_id in rejected:
                continue
            try:
                post = self.fetch_post(post_id)
            except PostFetchError:
                counters["fetch_failed"] += 1
                continue
            if post is None:
                counters["rejected_not_found"] += 1
                counters["rejected"].append(post_id)
                continue
            when = datetime.fromisoformat(post["created_at"])
            if not start <= when < end:
                counters["rejected_outside_window"] += 1
                counters["rejected"].append(post_id)
                continue
            post["harvest_window"] = window.key if window.start <= when < window.end else None
            _append(self.root / "posts.jsonl", post)
            self.seen.add(post_id)
            if window.start <= when < window.end:
                in_window.append(post_id)
        return in_window

    def run(self, on_batch: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        cursors = self.state["cursors"]
        counters = self.state["counters"]
        by_key = {w.key: w for w in self.windows}
        status = "COMPLETE"
        while True:
            active = [w for w in self.windows if not cursors[w.key]["done"]]
            if not active:
                break
            remaining = self.request.max_searches - counters["searches"]
            if remaining <= 0:
                status = "BUDGET_REACHED"
                break
            batch = active[: min(self.request.batch_size, remaining)]
            queries = {
                w.key: window_query(self.request.query, w, cursors[w.key]["max_id"]) for w in batch
            }
            replies, usage = self.search(queries)
            counters["searches"] += len(batch)
            counters["grok_calls"] += 1
            counters["input_tokens"] += int(usage.get("input_tokens") or 0)
            counters["output_tokens"] += int(usage.get("output_tokens") or 0)
            for key, query in queries.items():
                ids = replies.get(key) or []
                cursor = cursors[key]
                in_window = self._accept(by_key[key], ids, counters)
                _append(
                    self.root / "calls.jsonl",
                    {"window": key, "query": query, "returned": len(ids), "kept": len(in_window)},
                )
                if in_window:
                    cursor["max_id"] = str(min(int(i) for i in in_window) - 1)
                    cursor["empty_streak"] = 0
                    cursor["found"] += len(in_window)
                else:
                    cursor["empty_streak"] += 1
                    cursor["done"] = cursor["empty_streak"] >= EMPTY_STREAK_DONE
            self._save_state()
            if on_batch is not None:
                on_batch(self.summary("RUNNING"))
        summary = self.summary(status)
        self.state["summary"] = summary
        self._save_state()
        return summary

    def summary(self, status: str) -> dict[str, Any]:
        counters = self.state["counters"]
        cursors = self.state["cursors"].values()
        return {
            "status": status,
            "root": str(self.root),
            "posts": len(self.seen),
            "searches": counters["searches"],
            "grok_calls": counters["grok_calls"],
            "windows_total": len(self.windows),
            "windows_done": sum(1 for c in cursors if c["done"]),
            "rejected_not_found": counters["rejected_not_found"],
            "rejected_outside_window": counters["rejected_outside_window"],
            "fetch_failed": counters["fetch_failed"],
            "input_tokens": counters["input_tokens"],
            "output_tokens": counters["output_tokens"],
        }
