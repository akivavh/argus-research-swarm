"""Host-owned ingestion for explicitly declared local research sources.

The public request names paths.  Only the host resolves and reads those paths;
the run archive receives immutable raw/canonical bytes plus provenance, and a
separate projection exposes content (never paths) to workers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping, Sequence

from .archive import RunArchive, canonical_json, sha256_bytes
from .models import IntakeError


LOCAL_SOURCE_BUNDLE_PATH = "sources/local-sources.v1.json"

# grok-4.6 publishes a 500_000-token context (xAI model card, 2026-08-12).
# The sampling API enforces a tighter input budget. Observed live on the
# 2026-08-28/29 corpus runs: grok CLI exits 1 with
# `[input_too_large] Current message (N tokens) exceeds budget (475424 tokens)`
# at 527_318 / 590_025 / 592_463 tokens. That 475_424 figure is the ceiling
# the worker prompt must stay under — not member count, not a 500k window.
GROK_46_CONTEXT_TOKENS = 500_000
GROK_46_INPUT_BUDGET_TOKENS = 475_424
# Bytes/token on those rejections: 1_442_859/527_318 ≈ 2.74,
# 1_476_236/592_463 ≈ 2.49. 2.5 sits between them and keeps the 1_065_919-byte
# synthesis that completed (183 sources) under the cap while rejecting the
# 1_442_859-byte synthesis the API refused (203 sources). 4 bytes/token was
# the previous derivation; it under-counted tokens and let the failing
# prompts through intake.
BYTES_PER_TOKEN = 2.5
MAX_WORKER_PROMPT_BYTES = int(GROK_46_INPUT_BUDGET_TOKENS * BYTES_PER_TOKEN)
PROMPT_SCAFFOLD_RESERVE_BYTES = 64 * 1024
# Fence header+footer plus JSON metadata and a known_sources row. Observed
# extra on lot otros-049 (438 files, 702_541 content bytes, 1_476_236-byte
# prompt): 1_766 bytes/file. 2_000 is conservative wrapping, not content.
PROMPT_BYTES_PER_LOCAL_SOURCE = 2_000
MAX_LOCAL_SOURCE_TOTAL_BYTES = (
    MAX_WORKER_PROMPT_BYTES
    - PROMPT_SCAFFOLD_RESERVE_BYTES
    - PROMPT_BYTES_PER_LOCAL_SOURCE
)
MAX_LOCAL_SOURCE_BYTES = MAX_LOCAL_SOURCE_TOTAL_BYTES
# Host-safety ceiling for bytes read from disk. Distinct from
# MAX_LOCAL_SOURCE_BYTES, which is the worker prompt budget of
# canonical text. 32 MiB is tens of megabytes: it holds typical
# research PDFs (papers, the 3 MB image-only export in issue #59)
# while bounding RSS and pypdf parse time. It is not derived from
# grok-4.6's 475_424-token input budget.
MAX_LOCAL_SOURCE_HOST_READ_BYTES = 32 * 1024 * 1024
_AUDIT_EXTENSIONS = frozenset({".canvas", ".md", ".json", ".pdf"})
_MEDIA_TYPES = {
    ".canvas": "application/json",
    ".csv": "text/csv; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json",
    ".md": "text/markdown; charset=utf-8",
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml",
    ".yaml": "text/yaml; charset=utf-8",
    ".yml": "text/yaml; charset=utf-8",
}
_URL = re.compile(r"\bhttps?://[^\s<>\"'`]+", re.IGNORECASE)
_QUOTED = re.compile(r"(?P<quote>[\"'`])(?P<value>.+?)(?P=quote)")
_WINDOWS_AUDIT_ABSOLUTE = re.compile(
    r"(?<![\w:])(?:[A-Za-z]:[\\/]|\\\\)[^<>\r\n\"'`|]*?\.(?:canvas|md|json|pdf)\b",
    re.IGNORECASE,
)
_WINDOWS_DRIVE_AUDIT = re.compile(
    r"(?<![\w:])[A-Za-z]:[^\s<>\"'`|]*?\.(?:canvas|md|json|pdf)\b",
    re.IGNORECASE,
)
_POSIX_AUDIT_ABSOLUTE = re.compile(
    r"(?<![\w:])/(?!/)[^\s<>\r\n\"'`]*?\.(?:canvas|md|json|pdf)\b",
    re.IGNORECASE,
)
_WINDOWS_ABSOLUTE = re.compile(r"(?<![\w:])(?:[A-Za-z]:[\\/]|\\\\)[^\s<>\"'`|]+")
_POSIX_ABSOLUTE = re.compile(r"(?<![\w:])/[^\s<>\"'`]+")
_RELATIVE_AUDIT_PATH = re.compile(
    r"(?<![\w:])(?:\.{1,2}[\\/])?(?:[^\s<>\"'`()\[\]{},;:]+[\\/])+"
    r"[^\s<>\"'`()\[\]{},;:]+\.(?:canvas|md|json|pdf)\b",
    re.IGNORECASE,
)
_FILE_URI = re.compile(r"(?<![\w:])file://[^\s<>\"'`]+", re.IGNORECASE)
_RUNTIME_ARTIFACT_FILENAMES = frozenset(
    {
        "report.md",
        "controller-result.v1.json",
        "run-receipt.v1.json",
        "issue-packet.md",
    }
)


@dataclass(frozen=True, slots=True)
class FrozenLocalSource:
    source_id: str
    request_path: str
    declared_path: str
    raw_bytes: bytes
    source_sha256: str
    source_byte_count: int
    canonical_text: str
    canonical_sha256: str
    canonical_byte_count: int
    media_type: str
    captured_at: str
    modified_at: str

    def identity(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "request_path": self.request_path,
            "declared_path": self.declared_path,
            "source_sha256": self.source_sha256,
            "source_byte_count": self.source_byte_count,
            "canonical_sha256": self.canonical_sha256,
            "canonical_byte_count": self.canonical_byte_count,
            "media_type": self.media_type,
            "modified_at": self.modified_at,
        }


@dataclass(frozen=True, slots=True)
class FrozenLocalSourceBundle:
    sources: tuple[FrozenLocalSource, ...]
    source_set_sha256: str


def declared_local_source_paths(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise IntakeError("local_sources must be an array of file paths")
    output: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, str) or not raw.strip():
            raise IntakeError(f"local_sources[{index}] must be a non-empty file path")
        path = raw.strip()
        if len(path) > 4_096:
            raise IntakeError(f"local_sources[{index}] exceeds 4096 characters")
        key = _path_key(path)
        if key not in seen:
            seen.add(key)
            output.append(path)
    return tuple(output)


def reject_undeclared_local_source_mentions(
    request: Mapping[str, Any], declared_paths: Sequence[str]
) -> None:
    """Reject path-like prose before a run or provider invocation can exist."""

    mentions: list[str] = []
    for field in ("question", "deliverable", "constraints", "social_scope", "owner_context"):
        for text in _walk_strings(request.get(field)):
            # Exact declared locators may contain spaces. Remove only full
            # path literals before the generic detector so it cannot split a
            # valid declaration into false undeclared fragments.
            mentions.extend(
                _local_path_mentions(_mask_declared_path_literals(text, declared_paths))
            )
    declared_keys = {_path_key(path) for path in declared_paths}
    declared_names = {_path_name(path) for path in declared_paths}
    missing: list[str] = []
    for mention in mentions:
        if _path_key(mention) in declared_keys:
            continue
        # A bare filename in prose may refer to an explicitly declared path by
        # basename. A different absolute/relative locator with the same name
        # is still a different source and must fail closed.
        if _is_bare_filename(mention) and _path_name(mention) in declared_names:
            continue
        if mention not in missing:
            missing.append(mention)
    if missing:
        example = ", ".join(json.dumps(item, ensure_ascii=False) for item in missing)
        correction = json.dumps(missing, ensure_ascii=False)
        raise IntakeError(
            "Request text mentions local path(s) not declared in local_sources: "
            f"{example}. Add the exact correction `\"local_sources\": {correction}` "
            "before starting the run.",
            code="UNDECLARED_LOCAL_SOURCE",
        )


def estimated_local_source_prompt_bytes(content_bytes: int, source_count: int) -> int:
    """Host estimate of the worker prompt a lot of local sources will occupy.

    Content bytes alone under-count: each file is fenced, listed in
    ``local_source_documents``, and copied into ``known_sources``. That
    wrapping is what made 438 files / 702 KiB fail while 1 file / 702 KiB
    passed.
    """

    if content_bytes < 0 or source_count < 0:
        raise ValueError("content_bytes and source_count must be >= 0")
    return (
        int(content_bytes)
        + int(source_count) * PROMPT_BYTES_PER_LOCAL_SOURCE
        + PROMPT_SCAFFOLD_RESERVE_BYTES
    )


def freeze_local_sources(
    paths: Sequence[str],
    *,
    max_total_bytes: int | None = None,
) -> FrozenLocalSourceBundle | None:
    """Read each source once on the host and freeze its exact bytes and text."""

    if not paths:
        return None
    # Delayed import avoids a provider/local-source import cycle.
    from .retention import RetentionError, canonicalise

    total_cap = (
        MAX_LOCAL_SOURCE_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
    )
    # BATCHES passes n_lots * worker cap so the freeze can hold the whole
    # corpus; reject_lots_over_budget then names the lot that does not fit.
    # A single-worker freeze (None or one cap) must count wrapping here.
    single_worker_freeze = (
        max_total_bytes is None or max_total_bytes <= MAX_LOCAL_SOURCE_TOTAL_BYTES
    )
    frozen: list[FrozenLocalSource] = []
    total_bytes = 0
    for index, declaration in enumerate(paths, start=1):
        try:
            resolved = Path(declaration).expanduser().resolve(strict=True)
            if not resolved.is_file():
                raise OSError("path is not a regular file")
            before = resolved.stat()
            suffix = resolved.suffix.casefold()
            if before.st_size > MAX_LOCAL_SOURCE_HOST_READ_BYTES:
                raise IntakeError(
                    f"local_sources[{index - 1}] exceeds the host read ceiling: "
                    f"{before.st_size} bytes declared, "
                    f"limit {MAX_LOCAL_SOURCE_HOST_READ_BYTES} bytes, "
                    f"excess {before.st_size - MAX_LOCAL_SOURCE_HOST_READ_BYTES} bytes",
                    code="LOCAL_SOURCE_TOO_LARGE",
                )
            if suffix == ".pdf":
                # Worker budget applies to extracted text, not container
                # bytes. Read up to the host ceiling; st_size already passed.
                read_limit = MAX_LOCAL_SOURCE_HOST_READ_BYTES
            else:
                remaining = total_cap - total_bytes
                read_limit = min(MAX_LOCAL_SOURCE_BYTES, remaining)
                if before.st_size > read_limit:
                    raise IntakeError(
                        f"local_sources[{index - 1}] exceeds the worker prompt budget: "
                        f"{before.st_size} bytes declared, limit {read_limit} bytes, "
                        f"excess {before.st_size - read_limit} bytes",
                        code="LOCAL_SOURCE_TOO_LARGE",
                    )
            with resolved.open("rb") as handle:
                raw = handle.read(read_limit + 1)
            after = resolved.stat()
        except OSError as exc:
            raise IntakeError(
                f"Cannot read local_sources[{index - 1}] on the host: {declaration!r} ({exc}). "
                "Fix the path or remove it from local_sources; workers cannot read your disk.",
                code="LOCAL_SOURCE_UNREADABLE",
            ) from exc
        if (
            before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or getattr(before, "st_ino", None) != getattr(after, "st_ino", None)
        ):
            raise IntakeError(
                f"local_sources[{index - 1}] changed while the host was reading it: {declaration!r}",
                code="LOCAL_SOURCE_CHANGED",
            )
        if suffix == ".pdf":
            if len(raw) > MAX_LOCAL_SOURCE_HOST_READ_BYTES:
                raise IntakeError(
                    f"local_sources[{index - 1}] exceeds the host read ceiling: "
                    f"{len(raw)} bytes declared, "
                    f"limit {MAX_LOCAL_SOURCE_HOST_READ_BYTES} bytes, "
                    f"excess {len(raw) - MAX_LOCAL_SOURCE_HOST_READ_BYTES} bytes",
                    code="LOCAL_SOURCE_TOO_LARGE",
                )
        elif len(raw) > MAX_LOCAL_SOURCE_BYTES:
            raise IntakeError(
                f"local_sources[{index - 1}] exceeds the worker prompt budget: "
                f"{len(raw)} bytes declared, limit {MAX_LOCAL_SOURCE_BYTES} bytes, "
                f"excess {len(raw) - MAX_LOCAL_SOURCE_BYTES} bytes",
                code="LOCAL_SOURCE_TOO_LARGE",
            )
        media_type = _MEDIA_TYPES.get(suffix, "text/plain; charset=utf-8")

        def charge(increment: int, quantity: str) -> None:
            nonlocal total_bytes
            if increment > MAX_LOCAL_SOURCE_BYTES:
                raise IntakeError(
                    f"local_sources[{index - 1}] exceeds the worker prompt budget: "
                    f"{increment} {quantity}, limit {MAX_LOCAL_SOURCE_BYTES} bytes, "
                    f"excess {increment - MAX_LOCAL_SOURCE_BYTES} bytes",
                    code="LOCAL_SOURCE_TOO_LARGE",
                )
            next_total = total_bytes + increment
            if next_total > total_cap:
                raise IntakeError(
                    f"local_sources exceed the host freeze budget: "
                    f"{next_total} bytes declared, limit {total_cap} bytes, "
                    f"excess {next_total - total_cap} bytes",
                    code="LOCAL_SOURCE_TOO_LARGE",
                )
            if single_worker_freeze:
                estimated = estimated_local_source_prompt_bytes(
                    next_total, len(frozen) + 1
                )
                if estimated > MAX_WORKER_PROMPT_BYTES:
                    raise IntakeError(
                        f"local_sources exceed the worker prompt budget: "
                        f"{len(frozen) + 1} files, {next_total} content bytes, "
                        f"estimated {estimated} prompt bytes, "
                        f"limit {MAX_WORKER_PROMPT_BYTES} bytes "
                        f"({GROK_46_INPUT_BUDGET_TOKENS} tokens, grok-4.6 "
                        "[input_too_large] budget observed 2026-08-28/29)",
                        code="LOCAL_SOURCE_TOO_LARGE",
                    )
            total_bytes = next_total

        if suffix == ".pdf":
            try:
                canonical_text = canonicalise(raw, media_type)
            except RetentionError as exc:
                if exc.code == "CANONICAL_TEXT_EMPTY":
                    raise IntakeError(
                        f"local_sources[{index - 1}] produced no extractable text: "
                        f"{declaration!r}. PDF text extraction is not OCR; "
                        "provide a text-bearing PDF or OCR a scanned PDF first.",
                        code="LOCAL_SOURCE_NO_TEXT",
                    ) from exc
                raise IntakeError(
                    f"Cannot extract retainable text from local_sources[{index - 1}] "
                    f"{declaration!r}: {exc}",
                    code="LOCAL_SOURCE_INACCESSIBLE",
                ) from exc
            charge(len(canonical_text.encode("utf-8")), "bytes of extracted text")
        else:
            charge(len(raw), "bytes declared")
            try:
                canonical_text = canonicalise(raw, media_type)
            except RetentionError as exc:
                raise IntakeError(
                    f"Cannot extract retainable text from local_sources[{index - 1}] "
                    f"{declaration!r}: {exc}",
                    code="LOCAL_SOURCE_INACCESSIBLE",
                ) from exc
        canonical_bytes = canonical_text.encode("utf-8")
        raw_hash = hashlib.sha256(raw).hexdigest()
        source_id = f"source:local:{index}:{raw_hash[:20]}"
        frozen.append(
            FrozenLocalSource(
                source_id=source_id,
                request_path=declaration,
                declared_path=str(resolved),
                raw_bytes=raw,
                source_sha256=raw_hash,
                source_byte_count=len(raw),
                canonical_text=canonical_text,
                canonical_sha256=hashlib.sha256(canonical_bytes).hexdigest(),
                canonical_byte_count=len(canonical_bytes),
                media_type=media_type.partition(";")[0].strip().casefold(),
                captured_at=_utc_now(),
                modified_at=datetime.fromtimestamp(
                    after.st_mtime, tz=timezone.utc
                ).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            )
        )
    identity = {
        "schema_version": "local-source-set.v1",
        "sources": [item.identity() for item in frozen],
    }
    return FrozenLocalSourceBundle(tuple(frozen), sha256_bytes(canonical_json(identity)))


def write_local_source_bundle(
    archive: RunArchive, bundle: FrozenLocalSourceBundle | None
) -> dict[str, Any] | None:
    if bundle is None:
        return None
    rows: list[dict[str, Any]] = []
    for item in bundle.sources:
        token = _safe_token(item.source_id)
        suffix = _raw_suffix(item.media_type)
        raw_path = f"sources/local/raw/{token}{suffix}"
        canonical_path = f"sources/local/canonical/{token}.txt"
        archive.write_once(raw_path, item.raw_bytes)
        archive.write_once(canonical_path, item.canonical_text)
        retained = {
            "source_id": item.source_id,
            "url": "",
            "media_type": item.media_type,
            "raw_path": raw_path,
            "raw_sha256": item.source_sha256,
            "raw_byte_count": item.source_byte_count,
            "canonical_path": canonical_path,
            "canonical_sha256": item.canonical_sha256,
            "canonical_byte_count": item.canonical_byte_count,
            "canonical_line_count": len(item.canonical_text.splitlines()),
            "tool_name": "HostLocalSource",
            "trace_verified": False,
            "original_url": None,
            "final_url": None,
            "payload_kind": "host_local_source_snapshot",
            "raw_http_response_verified": False,
            "tool_call_id": None,
            "tool_result_sha256": None,
        }
        rows.append(
            {
                **item.identity(),
                "captured_at": item.captured_at,
                "retained_artifact": retained,
            }
        )
    body = {
        "schema_version": "local-source-bundle.v1",
        "source_set_sha256": bundle.source_set_sha256,
        "sources": rows,
    }
    manifest = {**body, "bundle_sha256": sha256_bytes(canonical_json(body))}
    archive.write_once(LOCAL_SOURCE_BUNDLE_PATH, canonical_json(manifest) + b"\n")
    return manifest


def load_local_source_bundle(run_root: Path) -> dict[str, Any] | None:
    """Read back and verify the host package, returning a worker-safe projection."""

    root = run_root.resolve()
    path = root / LOCAL_SOURCE_BUNDLE_PATH
    if not path.is_file():
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError(
            f"local source bundle is unreadable: {exc}", code="LOCAL_SOURCE_BUNDLE_INVALID"
        ) from exc
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema_version",
        "source_set_sha256",
        "sources",
        "bundle_sha256",
    }:
        raise IntakeError(
            "local source bundle has an unsupported shape",
            code="LOCAL_SOURCE_BUNDLE_INVALID",
        )
    body = {key: manifest[key] for key in ("schema_version", "source_set_sha256", "sources")}
    if (
        manifest["schema_version"] != "local-source-bundle.v1"
        or manifest["bundle_sha256"] != sha256_bytes(canonical_json(body))
        or not isinstance(manifest["sources"], list)
    ):
        raise IntakeError(
            "local source bundle hash or identity is invalid",
            code="LOCAL_SOURCE_BUNDLE_INVALID",
        )
    documents: list[dict[str, Any]] = []
    identities: list[dict[str, Any]] = []
    for row in manifest["sources"]:
        if not isinstance(row, Mapping) or set(row) != {
            "source_id",
            "request_path",
            "declared_path",
            "source_sha256",
            "source_byte_count",
            "canonical_sha256",
            "canonical_byte_count",
            "media_type",
            "modified_at",
            "captured_at",
            "retained_artifact",
        }:
            raise IntakeError(
                "local source bundle contains an invalid source",
                code="LOCAL_SOURCE_BUNDLE_INVALID",
            )
        retained = row.get("retained_artifact")
        if not isinstance(retained, Mapping):
            raise IntakeError(
                "local source bundle omits retained artifact metadata",
                code="LOCAL_SOURCE_BUNDLE_INVALID",
            )
        raw = _verified_archive_bytes(root, retained, "raw")
        canonical = _verified_archive_bytes(root, retained, "canonical")
        if hashlib.sha256(raw).hexdigest() != row.get("source_sha256"):
            raise IntakeError(
                "local source raw bytes differ from provenance",
                code="LOCAL_SOURCE_BUNDLE_INVALID",
            )
        if (
            retained.get("source_id") != row.get("source_id")
            or retained.get("raw_sha256") != row.get("source_sha256")
            or retained.get("raw_byte_count") != row.get("source_byte_count")
            or retained.get("canonical_sha256") != row.get("canonical_sha256")
            or retained.get("canonical_byte_count") != row.get("canonical_byte_count")
        ):
            raise IntakeError(
                "local source retained artifact differs from provenance",
                code="LOCAL_SOURCE_BUNDLE_INVALID",
            )
        try:
            content = canonical.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IntakeError(
                "local source canonical text is not UTF-8",
                code="LOCAL_SOURCE_BUNDLE_INVALID",
            ) from exc
        documents.append(
            {
                "source_id": row.get("source_id"),
                "source_sha256": row.get("source_sha256"),
                "content_sha256": row.get("canonical_sha256"),
                "captured_at": row.get("captured_at"),
                "media_type": row.get("media_type"),
                "content_utf8": content,
            }
        )
        identities.append(
            {
                key: row[key]
                for key in (
                    "source_id",
                    "request_path",
                    "declared_path",
                    "source_sha256",
                    "source_byte_count",
                    "canonical_sha256",
                    "canonical_byte_count",
                    "media_type",
                    "modified_at",
                )
            }
        )
    source_identity = {
        "schema_version": "local-source-set.v1",
        "sources": identities,
    }
    if manifest["source_set_sha256"] != sha256_bytes(canonical_json(source_identity)):
        raise IntakeError(
            "local source set hash differs from its provenance",
            code="LOCAL_SOURCE_BUNDLE_INVALID",
        )
    return {**manifest, "documents": documents}


def _verified_archive_bytes(root: Path, retained: Mapping[str, Any], kind: str) -> bytes:
    relative = retained.get(f"{kind}_path")
    digest = retained.get(f"{kind}_sha256")
    size = retained.get(f"{kind}_byte_count")
    if not isinstance(relative, str) or not isinstance(digest, str) or not isinstance(size, int):
        raise IntakeError(
            f"local source {kind} reference is invalid", code="LOCAL_SOURCE_BUNDLE_INVALID"
        )
    candidate = (root / PurePosixPath(relative)).resolve()
    try:
        candidate.relative_to(root)
        raw = candidate.read_bytes()
    except (ValueError, OSError) as exc:
        raise IntakeError(
            f"local source {kind} artifact is missing or escapes the run",
            code="LOCAL_SOURCE_BUNDLE_INVALID",
        ) from exc
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise IntakeError(
            f"local source {kind} artifact hash or size differs",
            code="LOCAL_SOURCE_BUNDLE_INVALID",
        )
    return raw


def _walk_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for child in value.values() for text in _walk_strings(child)]
    if isinstance(value, (list, tuple)):
        return [text for child in value for text in _walk_strings(child)]
    return []


def _local_path_mentions(text: str) -> list[str]:
    scrubbed = _URL.sub(" ", text)
    found: list[str] = []
    quoted_spans: list[tuple[int, int]] = []
    for match in _QUOTED.finditer(scrubbed):
        quoted_spans.append(match.span())
        candidate = _trim_candidate(match.group("value"))
        if _looks_like_local_path(candidate):
            found.append(candidate)
    unquoted = list(scrubbed)
    for start, end in quoted_spans:
        unquoted[start:end] = " " * (end - start)
    remainder = "".join(unquoted)
    claimed_spans: list[tuple[int, int]] = []
    for pattern in (
        _FILE_URI,
        _WINDOWS_AUDIT_ABSOLUTE,
        _WINDOWS_DRIVE_AUDIT,
        _POSIX_AUDIT_ABSOLUTE,
        _WINDOWS_ABSOLUTE,
        _POSIX_ABSOLUTE,
        _RELATIVE_AUDIT_PATH,
    ):
        for match in pattern.finditer(remainder):
            if any(match.start() < end and start < match.end() for start, end in claimed_spans):
                continue
            candidate = _trim_candidate(match.group(0))
            if _looks_like_local_path(candidate) and candidate not in found:
                found.append(candidate)
                claimed_spans.append(match.span())
    return found


def _looks_like_local_path(value: str) -> bool:
    if not value:
        return False
    if value.casefold().startswith("file://"):
        return True
    if "://" in value:
        return False
    windows = PureWindowsPath(value)
    if windows.drive:
        return True
    if (
        _is_bare_filename(value)
        and _path_name(value) in _RUNTIME_ARTIFACT_FILENAMES
    ):
        return False
    if _is_bare_filename(value):
        # A filename without location syntax is prose, not a host locator.
        # The explicit runtime-output branch above documents the common case;
        # the rule intentionally covers every other bare filename as well.
        return False
    posix = PurePosixPath(value)
    # `39,99 €/mes` and an in-prose `/word` are one slash plus one word.
    # A locator has another segment (`/tmp/notes.md`, `/etc/passwd`) or a suffix.
    names = [part for part in posix.parts if part != "/"]
    if posix.is_absolute() and len(names) == 1 and not posix.suffix:
        return False
    return bool(
        windows.is_absolute()
        or posix.is_absolute()
        or (
            posix.suffix.casefold() in _AUDIT_EXTENSIONS
            and posix.stem not in {"", "."}
            and ("/" in value or "\\" in value)
        )
    )


def _trim_candidate(value: str) -> str:
    return value.strip().rstrip(".,;:!?)]}")


def _path_key(value: str) -> str:
    try:
        return os.path.normcase(str(Path(value).expanduser().resolve(strict=False)))
    except (OSError, RuntimeError):
        return os.path.normcase(value)


def _path_name(value: str) -> str:
    names = {PureWindowsPath(value).name, PurePosixPath(value).name}
    return os.path.normcase(min((name for name in names if name), key=len, default=value))


def _is_bare_filename(value: str) -> bool:
    return "/" not in value and "\\" not in value


def _path_variants(value: str) -> set[str]:
    return {value, value.replace("\\", "/"), value.replace("/", "\\")}


def _replace_bounded_literal(text: str, literal: str, replacement: str) -> str:
    if not literal:
        return text
    pattern = re.compile(
        rf"(?<![\w/\\]){re.escape(literal)}(?![\w/\\-]|\.[\w-])",
        re.IGNORECASE if os.name == "nt" else 0,
    )
    return pattern.sub(lambda _match: replacement, text)


def _mask_declared_path_literals(text: str, declared_paths: Sequence[str]) -> str:
    output = text
    literals = {
        variant
        for path in declared_paths
        for variant in _path_variants(path)
    }
    for literal in sorted(literals, key=len, reverse=True):
        output = _replace_bounded_literal(output, literal, " ")
    return output


def mask_declared_local_source_paths(value: Any, declared_paths: Sequence[str]) -> Any:
    """Strip declared locators from a worker payload without pairing source ids.

    BATCHES workers receive a lot, not the whole corpus. Other lots' paths must
    still disappear from the prompt; they have no source_id in this projection.
    """

    if isinstance(value, str):
        return _mask_declared_path_literals(value, declared_paths)
    if isinstance(value, list):
        return [mask_declared_local_source_paths(item, declared_paths) for item in value]
    if isinstance(value, dict):
        return {
            key: mask_declared_local_source_paths(child, declared_paths)
            for key, child in value.items()
        }
    return value


def redact_declared_local_source_mentions(
    value: Any,
    declared_paths: Sequence[str],
    source_ids: Sequence[str],
) -> Any:
    """Return a worker projection with declared locators replaced by source IDs."""

    if len(declared_paths) != len(source_ids):
        raise ValueError("local source path and source-id counts differ")
    exact: dict[str, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    literal_ids: dict[str, list[str]] = {}
    for path, source_id in zip(declared_paths, source_ids, strict=True):
        exact.setdefault(_path_key(path), []).append(source_id)
        by_name.setdefault(_path_name(path), []).append(source_id)
        for variant in _path_variants(path):
            literal_ids.setdefault(variant, []).append(source_id)

    def label(ids: Sequence[str]) -> str:
        unique = list(dict.fromkeys(ids))
        return "[local source " + ", ".join(unique) + "]"

    def redact_segment(text: str) -> str:
        output = text
        for literal in sorted(literal_ids, key=len, reverse=True):
            output = _replace_bounded_literal(output, literal, label(literal_ids[literal]))
        for mention in _local_path_mentions(output):
            ids = exact.get(_path_key(mention))
            if ids is None and _is_bare_filename(mention):
                ids = by_name.get(_path_name(mention))
            if ids:
                output = output.replace(mention, label(ids))
        return output

    def redact_text(text: str) -> str:
        pieces: list[str] = []
        cursor = 0
        for match in _URL.finditer(text):
            pieces.append(redact_segment(text[cursor : match.start()]))
            pieces.append(match.group(0))
            cursor = match.end()
        pieces.append(redact_segment(text[cursor:]))
        return "".join(pieces)

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: redact_declared_local_source_mentions(
                child, declared_paths, source_ids
            )
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [
            redact_declared_local_source_mentions(child, declared_paths, source_ids)
            for child in value
        ]
    if isinstance(value, tuple):
        return tuple(
            redact_declared_local_source_mentions(child, declared_paths, source_ids)
            for child in value
        )
    return value


def _safe_token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _raw_suffix(media_type: str) -> str:
    if media_type == "application/pdf":
        return ".pdf"
    if media_type == "application/json":
        return ".json"
    if media_type == "text/html":
        return ".html"
    return ".bin"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


__all__ = [
    "FrozenLocalSourceBundle",
    "LOCAL_SOURCE_BUNDLE_PATH",
    "declared_local_source_paths",
    "freeze_local_sources",
    "load_local_source_bundle",
    "redact_declared_local_source_mentions",
    "reject_undeclared_local_source_mentions",
    "write_local_source_bundle",
]
