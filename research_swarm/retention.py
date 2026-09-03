"""Host-owned source retention and exact citation verification.

Retrieval happens inside a provider tool.  This module receives trace-verified
bytes, preserves them verbatim, creates a deterministic UTF-8 text projection,
and refuses to promote a quote that is absent or ambiguous.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
import codecs
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping

from pypdf import PdfReader

from .contracts.policy import citation_is_exact
from .provider import ProviderArtifact


class RetentionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _safe_token(value: str) -> str:
    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")[:48] or "source"
    return f"{readable}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]}"


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


class _HTMLTextExtractor(HTMLParser):
    _BLOCKS = {
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._suppressed = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() in {"script", "style", "noscript", "svg"}:
            self._suppressed += 1
        elif self._suppressed == 0 and tag.casefold() in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() in {"script", "style", "noscript", "svg"}:
            self._suppressed = max(0, self._suppressed - 1)
        elif self._suppressed == 0 and tag.casefold() in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._suppressed == 0:
            self.parts.append(data)

    def text(self) -> str:
        lines: list[str] = []
        for line in "".join(self.parts).splitlines():
            compact = re.sub(r"[\t\f\v ]+", " ", line).strip()
            if compact and (not lines or compact != lines[-1]):
                lines.append(compact)
        return "\n".join(lines)


@dataclass(frozen=True)
class RetainedArtifact:
    source_id: str
    url: str
    media_type: str
    raw_path: str
    raw_sha256: str
    raw_byte_count: int
    canonical_path: str
    canonical_sha256: str
    canonical_byte_count: int
    canonical_line_count: int
    tool_name: str
    trace_verified: bool
    original_url: str | None = None
    final_url: str | None = None
    payload_kind: str = "tool_returned_payload"
    raw_http_response_verified: bool = False
    tool_call_id: str | None = None
    tool_result_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def contract_ref(self) -> dict[str, str]:
        return {"path": self.canonical_path, "sha256": self.canonical_sha256}


class RetentionStore:
    """Retain immutable raw bytes and deterministic text below one run root."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def retain(self, artifact: ProviderArtifact) -> RetainedArtifact:
        if not artifact.trace_verified:
            raise RetentionError(
                "UNVERIFIED_PROVIDER_ARTIFACT",
                "only bytes bound to the provider trace may be retained as evidence",
            )
        if len(artifact.raw_bytes) > 128 * 1024 * 1024:
            raise RetentionError(
                "BLOCKED_RESOURCE_ENVELOPE",
                "provider artifact exceeds the retention integrity envelope",
            )
        token = _safe_token(artifact.source_id)
        declared_media_type = artifact.media_type
        media_type = declared_media_type.partition(";")[0].strip().casefold()
        extension = _raw_extension(media_type)
        raw_relative = Path("sources") / "raw" / f"{token}{extension}"
        canonical_relative = Path("sources") / "canonical" / f"{token}.txt"
        raw_path = self._resolve(raw_relative)
        canonical_path = self._resolve(canonical_relative)
        canonical_text = canonicalise(artifact.raw_bytes, declared_media_type)
        canonical_bytes = canonical_text.encode("utf-8")

        self._write_once(raw_path, artifact.raw_bytes)
        self._write_once(canonical_path, canonical_bytes)
        return RetainedArtifact(
            source_id=artifact.source_id,
            url=artifact.url,
            media_type=media_type,
            raw_path=raw_relative.as_posix(),
            raw_sha256=_sha256(artifact.raw_bytes),
            raw_byte_count=len(artifact.raw_bytes),
            canonical_path=canonical_relative.as_posix(),
            canonical_sha256=_sha256(canonical_bytes),
            canonical_byte_count=len(canonical_bytes),
            canonical_line_count=len(canonical_text.splitlines()),
            tool_name=artifact.tool_name,
            trace_verified=True,
            original_url=artifact.url,
            final_url=artifact.final_url or artifact.url,
            payload_kind=artifact.payload_kind,
            raw_http_response_verified=artifact.raw_http_response_verified,
            tool_call_id=artifact.tool_call_id,
            tool_result_sha256=artifact.tool_result_sha256,
        )

    def retained_text(self, retained: RetainedArtifact) -> str:
        path = self._resolve(Path(retained.canonical_path))
        raw = path.read_bytes()
        if _sha256(raw) != retained.canonical_sha256:
            raise RetentionError("RETAINED_ARTIFACT_DRIFT", retained.canonical_path)
        return raw.decode("utf-8")

    def verify_citation(
        self,
        retained: RetainedArtifact,
        *,
        quote: str,
        locator: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not quote:
            raise RetentionError("CITATION_QUOTE_EMPTY", "quote must be non-empty")
        text = self.retained_text(retained)
        resolved_locator = dict(locator) if locator is not None else _locate_unique_quote(text, quote)
        actual_locator = _locate_unique_quote(text, quote)
        requested_page = resolved_locator.get("page")
        if requested_page is not None and requested_page != actual_locator.get("page"):
            raise RetentionError(
                "CITATION_PAGE_MISMATCH",
                f"quote occurs on page {actual_locator.get('page')}, not page {requested_page}",
            )
        if requested_page is None and actual_locator.get("page") is not None:
            resolved_locator["page"] = actual_locator["page"]
        citation = {
            "source_id": retained.source_id,
            "artifact_sha256": retained.canonical_sha256,
            "locator": resolved_locator,
            "quote": quote,
        }
        if not citation_is_exact(citation, text):
            raise RetentionError(
                "CITATION_QUOTE_MISMATCH", "quote is absent from the retained locator"
            )
        selected = _selected_text(text, resolved_locator)
        if selected.count(quote) != 1:
            raise RetentionError(
                "CITATION_QUOTE_AMBIGUOUS",
                "quote must occur exactly once inside the retained locator",
            )
        return citation

    def verify(self, retained: RetainedArtifact) -> bool:
        try:
            raw = self._resolve(Path(retained.raw_path)).read_bytes()
            canonical = self._resolve(Path(retained.canonical_path)).read_bytes()
        except OSError:
            return False
        return bool(
            len(raw) == retained.raw_byte_count
            and _sha256(raw) == retained.raw_sha256
            and len(canonical) == retained.canonical_byte_count
            and _sha256(canonical) == retained.canonical_sha256
        )

    def _write_once(self, path: Path, content: bytes) -> None:
        if path.exists():
            if not path.is_file() or path.is_symlink() or path.read_bytes() != content:
                raise RetentionError(
                    "SOURCE_ID_COLLISION",
                    f"{path.name} already exists with different bytes",
                )
            return
        _atomic_write(path, content)

    def _resolve(self, relative: Path) -> Path:
        if relative.is_absolute():
            raise RetentionError("ARTIFACT_PATH_ESCAPE", str(relative))
        resolved = (self.root / relative).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise RetentionError("ARTIFACT_PATH_ESCAPE", str(relative)) from exc
        return resolved


def _raw_extension(media_type: str) -> str:
    if media_type in {"text/html", "application/xhtml+xml"}:
        return ".html"
    if media_type == "application/pdf":
        return ".pdf"
    if media_type in {"application/json", "application/ld+json"}:
        return ".json"
    return ".bin"


def canonicalise(raw: bytes, media_type: str) -> str:
    declared = media_type
    media_type = declared.partition(";")[0].strip().casefold()
    charset = "utf-8-sig"
    for parameter in declared.split(";")[1:]:
        key, separator, value = parameter.strip().partition("=")
        if separator and key.casefold() == "charset":
            candidate = value.strip().strip('"').casefold()
            try:
                codecs.lookup(candidate)
            except LookupError as exc:
                raise RetentionError("UNSUPPORTED_ENCODING", candidate) from exc
            charset = "utf-8-sig" if candidate in {"utf-8", "utf8"} else candidate
            break
    if media_type in {"text/html", "application/xhtml+xml"}:
        try:
            source = raw.decode(charset, errors="strict")
        except UnicodeDecodeError as exc:
            raise RetentionError("UNSUPPORTED_ENCODING", "HTML must be UTF-8") from exc
        parser = _HTMLTextExtractor()
        parser.feed(source)
        text = parser.text()
    elif media_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(raw))
            pages = [(page.extract_text() or "").strip() for page in reader.pages]
        except Exception as exc:  # pypdf exposes several parser-specific exceptions
            raise RetentionError("PDF_EXTRACTION_FAILED", str(exc)) from exc
        if not any(pages):
            raise RetentionError(
                "CANONICAL_TEXT_EMPTY", "source produced no retainable text"
            )
        # Page markers are part of the canonical projection, making page
        # locators reproducible even when extraction whitespace changes.
        text = "\n\n".join(
            f"--- PAGE {index} ---\n{page}"
            for index, page in enumerate(pages, start=1)
        )
    elif media_type.startswith("text/") or media_type in {
        "application/json",
        "application/ld+json",
        "application/xml",
    }:
        try:
            text = raw.decode(charset, errors="strict")
        except UnicodeDecodeError as exc:
            raise RetentionError("UNSUPPORTED_ENCODING", "text must be UTF-8") from exc
        text = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    else:
        raise RetentionError("UNSUPPORTED_MEDIA_TYPE", media_type or "missing media type")
    text = text.strip()
    if not text:
        raise RetentionError("CANONICAL_TEXT_EMPTY", "source produced no retainable text")
    return text + "\n"


def _selected_text(text: str, locator: Mapping[str, Any]) -> str:
    start = locator.get("line_start")
    end = locator.get("line_end")
    if not isinstance(start, int) or not isinstance(end, int):
        return text
    lines = text.splitlines()
    if start < 1 or end < start or end > len(lines):
        raise RetentionError("CITATION_LOCATOR_INVALID", str(dict(locator)))
    selected = "\n".join(lines[start - 1 : end])
    page = locator.get("page")
    if page is not None:
        actual = _page_for_line(lines, start)
        if actual != page:
            raise RetentionError("CITATION_PAGE_MISMATCH", str(dict(locator)))
    return selected


def _locate_unique_quote(text: str, quote: str) -> dict[str, int]:
    if text.count(quote) != 1:
        raise RetentionError(
            "CITATION_QUOTE_AMBIGUOUS",
            "quote is absent or occurs more than once in retained text",
        )
    offset = text.index(quote)
    end_offset = offset + len(quote)
    locator = {
        "line_start": text.count("\n", 0, offset) + 1,
        "line_end": text.count("\n", 0, max(offset, end_offset - 1)) + 1,
    }
    page = _page_for_line(text.splitlines(), locator["line_start"])
    if page is not None:
        locator["page"] = page
    return locator


def _page_for_line(lines: list[str], line_number: int) -> int | None:
    page: int | None = None
    for line in lines[:line_number]:
        match = re.fullmatch(r"--- PAGE (\d+) ---", line.strip())
        if match:
            page = int(match.group(1))
    return page


__all__ = [
    "RetainedArtifact",
    "RetentionError",
    "RetentionStore",
    "canonicalise",
]
