"""Small, durable registry for versioned specialist method snapshots.

The registry stores methods; it does not create workers, grant tool access, or
promote third-party personas to professional status.  A run-specific selection
is archived separately by :class:`research_swarm.catalog.Catalog`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import threading
import unicodedata
import uuid
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from .archive import RunArchive, _ExclusiveFileLock, atomic_write, canonical_json, sha256_bytes
from .models import (
    HISTORICAL_QUALIFICATION_STATES,
    Capability,
    RunState,
    drop_historical_qualification_state,
    validate_profile_ref,
    validate_specialist_profile_snapshot,
)


class ProfileRegistryError(RuntimeError):
    """A profile cannot be stored or selected without weakening provenance."""

    def __init__(self, message: str, code: str = "PROFILE_STORE_ERROR") -> None:
        self.code = code
        super().__init__(message)


_IDENTITY_FIELDS = frozenset({"profile_id", "version", "content_sha256"})
_SOURCE_BUNDLE_SCHEMA = "specialist-profile-source-bundle.v1"
_SOURCE_BUNDLE_MANIFEST = "manifest.v1.json"
_SOURCE_BUNDLE_ROLES = frozenset(
    {"METHOD", "REFERENCE", "LICENSE", "NOTICE", "METADATA", "ADAPTATION_DIFF"}
)
_SOURCE_BUNDLE_FIELDS = frozenset(
    {
        "schema_version",
        "bundle_id",
        "upstream_repository",
        "upstream_tag",
        "upstream_commit",
        "license",
        "domain_category",
        "files",
    }
)
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CLOCK$"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_LEGAL_DATA_CLASSES = frozenset(
    {
        "PUBLIC",
        "INTERNAL",
        "CONFIDENTIAL",
        "PERSONAL_DATA",
        "SPECIAL_CATEGORY_PERSONAL_DATA",
        "LEGALLY_PRIVILEGED",
    }
)
_NORMALIZE_HINT = "run `research-swarm profiles normalize`"
_ACTIVE_RUN_STATES = frozenset({RunState.RUNNING, RunState.QUEUED})


def _lease_is_live(lease_expires_at: str | None, *, now: datetime) -> bool:
    if not isinstance(lease_expires_at, str) or not lease_expires_at.strip():
        return False
    try:
        expires = datetime.fromisoformat(lease_expires_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > now


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8") + b"\n"


def _semantic_sha256(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


def _profile_identity(snapshot: Mapping[str, Any]) -> dict[str, str]:
    return {
        "profile_id": str(snapshot["profile_id"]),
        "version": str(snapshot["version"]),
        "content_sha256": str(snapshot["content_sha256"]),
    }


def _method_content(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Return the evaluated method, excluding version and hash metadata."""

    value = deepcopy(dict(snapshot))
    for field in ("version", "content_sha256", "qualification_state", "qualification"):
        value.pop(field, None)
    return value


def _identity_ref(value: Any, *, label: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ProfileRegistryError(f"{label} has an invalid profile identity shape")
    extra = set(value) - _IDENTITY_FIELDS - {"qualification_state"}
    missing = _IDENTITY_FIELDS - set(value)
    if extra or missing:
        raise ProfileRegistryError(f"{label} has an invalid profile identity shape")
    normalized = {name: value[name] for name in _IDENTITY_FIELDS}
    if not all(isinstance(item, str) and item.strip() for item in normalized.values()):
        raise ProfileRegistryError(f"{label} profile identity values must be strings")
    digest = normalized["content_sha256"]
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ProfileRegistryError(f"{label}.content_sha256 is invalid")
    if "qualification_state" in value:
        state = value["qualification_state"]
        if state not in HISTORICAL_QUALIFICATION_STATES:
            raise ProfileRegistryError(f"{label}.qualification_state is invalid")
    return normalized


def _identity_name(profile_id: str, version: str) -> str:
    digest = hashlib.sha256(f"{profile_id}\0{version}".encode("utf-8")).hexdigest()
    return f"profile-{digest}.json"


def _peek_profile_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _registry_error_is_fail_closed(exc: ProfileRegistryError) -> bool:
    message = str(exc).lower()
    return (
        "unsafe" in message
        or "receipt_sha256" in message
        or "promotion" in message
    )


def _normal_words(value: str) -> frozenset[str]:
    ignored = frozenset(
        {
            "a",
            "an",
            "and",
            "for",
            "from",
            "in",
            "of",
            "on",
            "or",
            "the",
            "to",
            "with",
        }
    )
    return frozenset(
        word
        for word in re.findall(r"[a-z0-9]+", value.casefold())
        if len(word) >= 3 and word not in ignored
    )


def _domain_score(profile_domain: str, requested_domain: str) -> int | None:
    requested = requested_domain.strip().casefold()
    profile = profile_domain.strip().casefold()
    if requested == "*":
        return 0
    if not requested or not profile:
        return None
    if requested == profile:
        return 10_000
    if profile in requested or requested in profile:
        return 5_000
    overlap = _normal_words(profile) & _normal_words(requested)
    return len(overlap) if overlap else None


def _version_key(value: str) -> tuple[tuple[int, Any], ...]:
    """Deterministic natural ordering without claiming full SemVer support."""

    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.findall(r"\d+|[^\d]+", value)
    )


def _selection_day(value: date | str | None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date()
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ProfileRegistryError("selection_date datetime must include a timezone")
        return value.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ProfileRegistryError("selection_date must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ProfileRegistryError("selection_date must be a valid calendar date") from exc


def _is_link_or_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ProfileRegistryError(f"cannot inspect source bundle path {path}: {exc}") from exc
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(
        attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _canonical_bundle_path(value: Any) -> str:
    if not isinstance(value, str) or not value or value != unicodedata.normalize("NFC", value):
        raise ProfileRegistryError("source bundle paths must be non-empty NFC strings")
    if "\\" in value or "\x00" in value:
        raise ProfileRegistryError(f"unsafe source bundle path: {value!r}")
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise ProfileRegistryError(f"unsafe source bundle path: {value!r}")
    for part in pure.parts:
        if ":" in part or part.endswith((".", " ")):
            raise ProfileRegistryError(f"unsafe source bundle path: {value!r}")
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise ProfileRegistryError(f"unsafe source bundle path: {value!r}")
    canonical = pure.as_posix()
    if canonical != value:
        raise ProfileRegistryError(f"non-canonical source bundle path: {value!r}")
    return canonical


def _json_object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ProfileRegistryError(f"duplicate JSON key in source bundle manifest: {key}")
        value[key] = item
    return value


def _stable_signature(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(info.st_dev),
        int(info.st_ino),
        int(info.st_size),
        int(info.st_mtime_ns),
        int(info.st_ctime_ns),
        int(getattr(info, "st_file_attributes", 0)),
    )


def _read_stable_bundle_file(path: Path, root: Path) -> bytes:
    try:
        path.resolve(strict=True).relative_to(root)
    except (OSError, ValueError) as exc:
        raise ProfileRegistryError(f"source bundle path escapes its root: {path}") from exc
    if _is_link_or_reparse(path):
        raise ProfileRegistryError(f"source bundle contains a symlink/reparse point: {path}")
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ProfileRegistryError(f"source bundle entry is not a regular file: {path}")
        first = path.read_bytes()
        middle = path.lstat()
        second = path.read_bytes()
        after = path.lstat()
    except OSError as exc:
        raise ProfileRegistryError(f"cannot read source bundle file {path}: {exc}") from exc
    if (
        _stable_signature(before) != _stable_signature(middle)
        or _stable_signature(middle) != _stable_signature(after)
        or first != second
    ):
        raise ProfileRegistryError(f"source bundle bytes changed during import: {path}")
    if not first:
        raise ProfileRegistryError(f"source bundle files must be non-empty: {path}")
    return first


def _walk_source_bundle(root: Path) -> dict[str, Path]:
    if _is_link_or_reparse(root) or not root.is_dir():
        raise ProfileRegistryError("source bundle root must be a real directory")
    files: dict[str, Path] = {}
    canonical_keys: dict[str, str] = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        if _is_link_or_reparse(directory) or not directory.is_dir():
            raise ProfileRegistryError(
                f"source bundle contains a symlink/reparse directory: {directory}"
            )
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise ProfileRegistryError(f"cannot enumerate source bundle {directory}: {exc}") from exc
        for entry in entries:
            path = Path(entry.path)
            if _is_link_or_reparse(path):
                raise ProfileRegistryError(
                    f"source bundle contains a symlink/reparse point: {path}"
                )
            try:
                relative = _canonical_bundle_path(path.relative_to(root).as_posix())
            except ValueError as exc:
                raise ProfileRegistryError(f"source bundle path escapes its root: {path}") from exc
            canonical_key = unicodedata.normalize("NFC", relative).casefold()
            previous = canonical_keys.get(canonical_key)
            if previous is not None and previous != relative:
                raise ProfileRegistryError(
                    f"duplicate source bundle path after canonicalization: {previous!r}, {relative!r}"
                )
            canonical_keys[canonical_key] = relative
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
            elif entry.is_file(follow_symlinks=False):
                files[relative] = path
            else:
                raise ProfileRegistryError(f"unsupported source bundle entry: {path}")
    return files


@dataclass(frozen=True, slots=True)
class _LoadedSourceBundle:
    root: Path
    manifest: Mapping[str, Any]
    file_bytes: Mapping[str, bytes]
    inventory: tuple[Mapping[str, Any], ...]
    tree_sha256: str
    adaptation_diff_sha256: str


def _load_candidate_source_bundle(bundle_root: str | Path) -> _LoadedSourceBundle:
    requested_root = Path(bundle_root).expanduser()
    try:
        root = requested_root.resolve(strict=True)
    except OSError as exc:
        raise ProfileRegistryError(f"source bundle root is missing: {requested_root}") from exc
    actual_paths = _walk_source_bundle(root)
    manifest_path = actual_paths.get(_SOURCE_BUNDLE_MANIFEST)
    if manifest_path is None:
        raise ProfileRegistryError(f"source bundle requires {_SOURCE_BUNDLE_MANIFEST}")
    manifest_bytes = _read_stable_bundle_file(manifest_path, root)
    try:
        manifest = json.loads(
            manifest_bytes.decode("utf-8"), object_pairs_hook=_json_object_without_duplicates
        )
    except ProfileRegistryError:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ProfileRegistryError(f"invalid source bundle manifest: {exc}") from exc
    if not isinstance(manifest, dict) or set(manifest) != _SOURCE_BUNDLE_FIELDS:
        raise ProfileRegistryError("source bundle manifest has an invalid shape")
    if manifest["schema_version"] != _SOURCE_BUNDLE_SCHEMA:
        raise ProfileRegistryError("source bundle manifest schema_version is invalid")
    for name in ("bundle_id", "upstream_repository", "upstream_tag", "license"):
        if not isinstance(manifest[name], str) or not manifest[name].strip():
            raise ProfileRegistryError(f"source bundle manifest.{name} is required")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", manifest["bundle_id"]):
        raise ProfileRegistryError("source bundle manifest.bundle_id is invalid")
    if manifest["upstream_commit"] is not None and (
        not isinstance(manifest["upstream_commit"], str)
        or not manifest["upstream_commit"].strip()
    ):
        raise ProfileRegistryError("source bundle manifest.upstream_commit is invalid")
    if manifest["domain_category"] not in {"GENERAL", "LEGAL"}:
        raise ProfileRegistryError("source bundle manifest.domain_category is invalid")
    entries = manifest["files"]
    if not isinstance(entries, list) or not entries:
        raise ProfileRegistryError("source bundle manifest.files must be non-empty")
    expected_paths = {_SOURCE_BUNDLE_MANIFEST}
    manifest_entries: dict[str, Mapping[str, str]] = {}
    canonical_keys = {_SOURCE_BUNDLE_MANIFEST.casefold()}
    roles: dict[str, list[str]] = {role: [] for role in _SOURCE_BUNDLE_ROLES}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "role", "sha256"}:
            raise ProfileRegistryError("source bundle file entry has an invalid shape")
        relative = _canonical_bundle_path(entry["path"])
        if relative == _SOURCE_BUNDLE_MANIFEST:
            raise ProfileRegistryError("manifest.v1.json cannot list itself")
        canonical_key = relative.casefold()
        if canonical_key in canonical_keys:
            raise ProfileRegistryError(f"duplicate source bundle path: {relative}")
        canonical_keys.add(canonical_key)
        role = entry["role"]
        digest = entry["sha256"]
        if role not in _SOURCE_BUNDLE_ROLES:
            raise ProfileRegistryError(f"invalid source bundle role for {relative}")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ProfileRegistryError(f"invalid source bundle SHA-256 for {relative}")
        if role == "METHOD" and PurePosixPath(relative).name not in {"CLAUDE.md", "SKILL.md"}:
            raise ProfileRegistryError("METHOD entries must be CLAUDE.md or SKILL.md")
        if role == "REFERENCE" and not relative.startswith("references/"):
            raise ProfileRegistryError("REFERENCE entries must live below references/")
        if relative.startswith("references/") and role != "REFERENCE":
            raise ProfileRegistryError("files below references/ must use the REFERENCE role")
        leaf = PurePosixPath(relative).name
        if role == "LICENSE" and not (leaf == "LICENSE" or leaf.startswith("LICENSE.")):
            raise ProfileRegistryError("LICENSE entries must use a LICENSE filename")
        if role == "NOTICE" and not (leaf == "NOTICE" or leaf.startswith("NOTICE.")):
            raise ProfileRegistryError("NOTICE entries must use a NOTICE filename")
        roles[role].append(relative)
        expected_paths.add(relative)
        manifest_entries[relative] = {
            "path": relative,
            "role": role,
            "sha256": digest,
        }
    if not roles["METHOD"]:
        raise ProfileRegistryError("source bundle requires at least one CLAUDE.md or SKILL.md")
    if len(roles["LICENSE"]) != 1:
        raise ProfileRegistryError("source bundle requires exactly one LICENSE file")
    if len(roles["ADAPTATION_DIFF"]) != 1:
        raise ProfileRegistryError("source bundle requires exactly one ADAPTATION_DIFF file")
    if len(roles["NOTICE"]) > 1:
        raise ProfileRegistryError("source bundle permits at most one NOTICE file")
    if set(actual_paths) != expected_paths:
        missing = sorted(expected_paths - set(actual_paths))
        extra = sorted(set(actual_paths) - expected_paths)
        raise ProfileRegistryError(
            f"source bundle inventory mismatch: missing={missing}, extra={extra}"
        )
    captured: dict[str, bytes] = {_SOURCE_BUNDLE_MANIFEST: manifest_bytes}
    inventory: list[Mapping[str, Any]] = [
        {
            "path": _SOURCE_BUNDLE_MANIFEST,
            "role": "MANIFEST",
            "size": len(manifest_bytes),
            "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        }
    ]
    for relative in sorted(manifest_entries):
        raw = _read_stable_bundle_file(actual_paths[relative], root)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != manifest_entries[relative]["sha256"]:
            raise ProfileRegistryError(f"source bundle bytes do not match manifest: {relative}")
        captured[relative] = raw
        inventory.append(
            {
                "path": relative,
                "role": manifest_entries[relative]["role"],
                "size": len(raw),
                "sha256": digest,
            }
        )
    inventory.sort(key=lambda item: str(item["path"]))
    tree = {
        "schema_version": "specialist-profile-source-tree.v1",
        "files": [
            {"path": item["path"], "size": item["size"], "sha256": item["sha256"]}
            for item in inventory
        ],
    }
    adaptation_path = roles["ADAPTATION_DIFF"][0]
    return _LoadedSourceBundle(
        root=root,
        manifest=manifest,
        file_bytes=captured,
        inventory=tuple(inventory),
        tree_sha256=_semantic_sha256(tree),
        adaptation_diff_sha256=hashlib.sha256(captured[adaptation_path]).hexdigest(),
    )


def inspect_candidate_bundle(bundle_root: str | Path) -> dict[str, Any]:
    """Validate a source bundle without registering or promoting a profile."""

    loaded = _load_candidate_source_bundle(bundle_root)
    return {
        "schema_version": "specialist-profile-source-bundle-inspection.v1",
        "bundle_id": loaded.manifest["bundle_id"],
        "upstream_repository": loaded.manifest["upstream_repository"],
        "upstream_tag": loaded.manifest["upstream_tag"],
        "upstream_commit": loaded.manifest["upstream_commit"],
        "license": loaded.manifest["license"],
        "domain_category": loaded.manifest["domain_category"],
        "source_bundle_tree_sha256": loaded.tree_sha256,
        "adaptation_diff_sha256": loaded.adaptation_diff_sha256,
        "source_status": "CANDIDATE_SOURCE_ONLY_AFTER_REBASE",
        "files": [dict(item) for item in loaded.inventory],
    }


@dataclass(frozen=True, slots=True)
class ProfileSelection:
    """A validated reusable snapshot chosen by the registry."""

    _snapshot: Mapping[str, Any]

    @property
    def snapshot(self) -> dict[str, Any]:
        return deepcopy(dict(self._snapshot))

    @property
    def human_review_required(self) -> bool:
        return self._snapshot.get("human_review_required") is True

    @property
    def authorized_data_classes(self) -> tuple[str, ...]:
        return tuple(str(item) for item in self._snapshot.get("authorized_data_classes", ()))

    @property
    def requalification_due(self) -> str | None:
        value = self._snapshot.get("requalification_due")
        return str(value) if value is not None else None

    def profile_ref(self, selection_reason: str) -> dict[str, Any]:
        if not isinstance(selection_reason, str) or not selection_reason.strip():
            raise ProfileRegistryError("selection_reason must be a non-empty string")
        snapshot = self._snapshot
        value: dict[str, Any] = {
            "profile_id": snapshot["profile_id"],
            "version": snapshot["version"],
            "content_sha256": snapshot["content_sha256"],
            "selection_reason": selection_reason.strip(),
        }
        if snapshot.get("human_review_required") is True:
            value["human_review_required"] = True
        if "qualification_state" in snapshot:
            value["qualification_state"] = snapshot["qualification_state"]
        return validate_profile_ref(value)


class ProfileRegistry:
    """Filesystem-backed immutable profile registry.

    Files are addressed by profile identity and validated again on every read,
    so the registry can be reconstructed without a database or mutable index.
    """

    def __init__(self, root: str | Path, *, ensure_dirs: bool = True) -> None:
        self.root = Path(root).expanduser().resolve()
        # Production passes <archive-root>/profile-registry.  Keeping the
        # fallback makes an isolated registry fixture self-contained.
        self.archive_root = self.root.parent if self.root.name == "profile-registry" else self.root
        self.profiles_dir = self.root / "profiles"
        self.imports_dir = self.root / "imports"
        self._lock = threading.RLock()
        self._process_lock_path = self.root / ".profile-registry.lock"
        if ensure_dirs:
            self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.imports_dir.mkdir(parents=True, exist_ok=True)

    def register(self, snapshot: Mapping[str, Any]) -> ProfileSelection:
        self._ensure_dirs()
        prepared = drop_historical_qualification_state(snapshot)
        normalized = validate_specialist_profile_snapshot(prepared)
        return self._store(normalized)

    def _store(self, normalized: Mapping[str, Any]) -> ProfileSelection:
        path = self.profiles_dir / _identity_name(
            normalized["profile_id"], normalized["version"]
        )
        content = _canonical_bytes(normalized)
        # Every MCP client owns a different process.  The in-process lock keeps
        # threads orderly; the filesystem lock makes immutable identity real
        # across Claude, Codex, Cursor, and detached supervisors.
        with self._lock, _ExclusiveFileLock(self._process_lock_path):
            if path.exists():
                current = self._read(path)
                if current != normalized:
                    raise ProfileRegistryError(
                        f"immutable profile collision for {normalized['profile_id']}@{normalized['version']}"
                    )
            else:
                self._write_once(path, content)
        return ProfileSelection(dict(normalized))

    def get(self, profile_id: str, version: str | None = None) -> ProfileSelection:
        matches: list[ProfileSelection] = []
        invalid_reason: str | None = None
        if self.profiles_dir.is_dir():
            with self._lock:
                for path in sorted(self.profiles_dir.glob("profile-*.json")):
                    try:
                        snapshot = self._read(path)
                    except ProfileRegistryError as exc:
                        raw = _peek_profile_json(path)
                        if (
                            isinstance(raw, dict)
                            and raw.get("profile_id") == profile_id
                            and (version is None or raw.get("version") == version)
                        ):
                            invalid_reason = str(exc)
                        continue
                    if snapshot["profile_id"] != profile_id:
                        continue
                    if version is not None and snapshot["version"] != version:
                        continue
                    matches.append(ProfileSelection(snapshot))
        if matches:
            matches.sort(key=lambda item: _version_key(item.snapshot["version"]), reverse=True)
            return matches[0]
        if invalid_reason is not None:
            suffix = f"@{version}" if version is not None else ""
            raise ProfileRegistryError(
                f"profile exists but does not validate: {profile_id}{suffix}: {invalid_reason}",
                code="PROFILE_INVALID",
            )
        suffix = f"@{version}" if version is not None else ""
        raise ProfileRegistryError(f"profile not found: {profile_id}{suffix}")

    def dropped_entries(self) -> list[dict[str, str]]:
        dropped: list[dict[str, str]] = []
        if not self.profiles_dir.is_dir():
            return dropped
        with self._lock:
            for path in sorted(self.profiles_dir.glob("profile-*.json")):
                try:
                    snapshot = self._read(path)
                except ProfileRegistryError as exc:
                    raw = _peek_profile_json(path)
                    identity = path.name
                    if isinstance(raw, dict) and raw.get("profile_id"):
                        identity = str(raw["profile_id"])
                    dropped.append({"id": identity, "reason": str(exc)})
        return dropped

    def list(
        self,
        *,
        capability: str | None = None,
        domain: str | None = None,
    ) -> list[ProfileSelection]:
        if capability is not None:
            try:
                capability = Capability(str(capability)).value
            except ValueError as exc:
                raise ProfileRegistryError(
                    f"unknown capability: {capability}; expected "
                    + ", ".join(sorted(item.value for item in Capability))
                ) from exc
        selections: list[ProfileSelection] = []
        if not self.profiles_dir.is_dir():
            return selections
        with self._lock:
            for path in sorted(self.profiles_dir.glob("profile-*.json")):
                snapshot = self._read(path)
                if capability is not None and snapshot["capability"] != capability:
                    continue
                if domain is not None and _domain_score(snapshot["domain"], domain) is None:
                    continue
                selections.append(ProfileSelection(snapshot))
        return selections

    def list_readable(
        self,
        *,
        capability: str | None = None,
        domain: str | None = None,
    ) -> list[ProfileSelection]:
        """Like list(), but skip half-written files. Unsafe entries still raise."""

        selections: list[ProfileSelection] = []
        if not self.profiles_dir.is_dir():
            return self.list(capability=capability, domain=domain)
        if capability is not None:
            try:
                capability = Capability(str(capability)).value
            except ValueError as exc:
                raise ProfileRegistryError(
                    f"unknown capability: {capability}; expected "
                    + ", ".join(sorted(item.value for item in Capability))
                ) from exc
        with self._lock:
            for path in sorted(self.profiles_dir.glob("profile-*.json")):
                try:
                    snapshot = self._read(path)
                except ProfileRegistryError as exc:
                    if _registry_error_is_fail_closed(exc):
                        raise
                    continue
                if capability is not None and snapshot["capability"] != capability:
                    continue
                if domain is not None and _domain_score(snapshot["domain"], domain) is None:
                    continue
                selections.append(ProfileSelection(snapshot))
        return selections

    list_profiles = list

    def select(
        self,
        capability: str,
        domain: str,
        required_tools: Iterable[str] = (),
        required_inputs: Iterable[str] = (),
        selection_date: date | str | None = None,
        data_class: str = "PUBLIC",
    ) -> ProfileSelection | None:
        try:
            capability_value = Capability(str(capability)).value
        except ValueError as exc:
            raise ProfileRegistryError(
                f"unknown capability: {capability}; expected "
                + ", ".join(sorted(item.value for item in Capability))
            ) from exc
        available_tools = {str(item) for item in required_tools}
        available_inputs = {str(item) for item in required_inputs}
        effective_day = _selection_day(selection_date)
        if not isinstance(data_class, str) or data_class not in _LEGAL_DATA_CLASSES:
            raise ProfileRegistryError("data_class is not a recognized legal data class")
        all_compatible = self.list(capability=capability_value)
        ranked: list[tuple[int, tuple[tuple[int, Any], ...], str, ProfileSelection]] = []
        for selection in all_compatible:
            snapshot = selection.snapshot
            if snapshot.get("regulated_domain") == "LEGAL":
                if effective_day > date.fromisoformat(snapshot["requalification_due"]):
                    continue
                if data_class not in snapshot["authorized_data_classes"]:
                    continue
            score = _domain_score(snapshot["domain"], domain)
            if score is None:
                continue
            if not set(snapshot["required_tools"]) <= available_tools:
                continue
            if not set(snapshot["required_inputs"]) <= available_inputs:
                continue
            ranked.append(
                (
                    score,
                    _version_key(snapshot["version"]),
                    snapshot["profile_id"],
                    selection,
                )
            )
        if not ranked:
            return None
        ranked.sort(key=lambda item: item[:-1], reverse=True)
        return ranked[0][-1]

    def import_candidate_bytes(
        self,
        raw_bytes: bytes,
        snapshot: Mapping[str, Any],
    ) -> ProfileSelection:
        if not isinstance(raw_bytes, bytes) or not raw_bytes:
            raise ProfileRegistryError("candidate import bytes must be non-empty")
        prepared = drop_historical_qualification_state(snapshot)
        normalized = validate_specialist_profile_snapshot(prepared)
        if "source_bundle_tree_sha256" in normalized["provenance"]:
            raise ProfileRegistryError(
                "bundle provenance requires import_candidate_bundle, not a single-byte import"
            )
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if normalized["provenance"]["upstream_sha256"] != digest:
            raise ProfileRegistryError(
                "candidate provenance.upstream_sha256 does not match imported bytes"
            )
        self._ensure_dirs()
        with self._lock, _ExclusiveFileLock(self._process_lock_path):
            profile_path = self.profiles_dir / _identity_name(
                normalized["profile_id"], normalized["version"]
            )
            if profile_path.exists() and self._read(profile_path) != normalized:
                raise ProfileRegistryError(
                    f"immutable profile collision for {normalized['profile_id']}@{normalized['version']}"
                )
            self._write_once(self.imports_dir / f"candidate-{digest}.bin", raw_bytes)
        return self.register(normalized)

    def import_candidate_bundle(
        self,
        bundle_root: str | Path,
        snapshot: Mapping[str, Any],
    ) -> ProfileSelection:
        """Seal a canonical external method bundle and register it.

        The input directory is a deliberately small, explicit rebase bundle,
        not an upstream repository checkout.  Every file must be inventoried by
        ``manifest.v1.json`` and remain byte-stable while it is captured.
        """

        prepared = drop_historical_qualification_state(snapshot)
        normalized = validate_specialist_profile_snapshot(prepared)
        loaded = _load_candidate_source_bundle(bundle_root)
        if loaded.manifest["domain_category"] == "LEGAL" and normalized.get(
            "regulated_domain"
        ) != "LEGAL":
            raise ProfileRegistryError(
                "LEGAL source bundles require regulated_domain=LEGAL and complete legal metadata"
            )
        provenance = normalized["provenance"]
        required_bundle_fields = {
            "upstream_tag",
            "source_bundle_tree_sha256",
            "adaptation_diff_sha256",
        }
        if not required_bundle_fields <= set(provenance):
            raise ProfileRegistryError("candidate bundle snapshot lacks bundle provenance")
        expected = {
            "origin": loaded.manifest["upstream_repository"],
            "license": loaded.manifest["license"],
            "upstream_commit": loaded.manifest["upstream_commit"],
            "upstream_tag": loaded.manifest["upstream_tag"],
            "upstream_sha256": loaded.tree_sha256,
            "source_bundle_tree_sha256": loaded.tree_sha256,
            "adaptation_diff_sha256": loaded.adaptation_diff_sha256,
        }
        mismatched = sorted(
            name for name, expected_value in expected.items() if provenance.get(name) != expected_value
        )
        if mismatched:
            raise ProfileRegistryError(
                "candidate bundle provenance mismatch: " + ", ".join(mismatched)
            )

        # Capture a second complete view before publishing.  This catches a
        # source modified after inspection but before the immutable write.
        confirmed = _load_candidate_source_bundle(loaded.root)
        if (
            confirmed.tree_sha256 != loaded.tree_sha256
            or confirmed.adaptation_diff_sha256 != loaded.adaptation_diff_sha256
            or dict(confirmed.file_bytes) != dict(loaded.file_bytes)
        ):
            raise ProfileRegistryError("source bundle bytes changed during import")

        # Keep the on-disk prefix short enough for default Windows path limits;
        # the complete collision-resistant digest remains the directory key.
        self._ensure_dirs()
        bundle_dir = self.imports_dir / f"b-{confirmed.tree_sha256}"
        seal = {
            "schema_version": "specialist-profile-source-bundle-seal.v1",
            "source_status": "CANDIDATE_SOURCE_ONLY_AFTER_REBASE",
            "bundle_id": confirmed.manifest["bundle_id"],
            "source_bundle_tree_sha256": confirmed.tree_sha256,
            "adaptation_diff_sha256": confirmed.adaptation_diff_sha256,
            "upstream_repository": confirmed.manifest["upstream_repository"],
            "upstream_tag": confirmed.manifest["upstream_tag"],
            "upstream_commit": confirmed.manifest["upstream_commit"],
            "license": confirmed.manifest["license"],
            "domain_category": confirmed.manifest["domain_category"],
            "candidate_profile": _profile_identity(normalized),
            "files": [dict(item) for item in confirmed.inventory],
        }
        with self._lock, _ExclusiveFileLock(self._process_lock_path):
            self._prepare_bundle_destination(bundle_dir)
            files_root = bundle_dir / "f"
            for relative, raw in sorted(confirmed.file_bytes.items()):
                destination = files_root.joinpath(*PurePosixPath(relative).parts)
                self._prepare_bundle_destination(destination.parent, root=bundle_dir)
                self._write_once(destination, raw)
            self._write_once(bundle_dir / "seal-manifest.v1.json", _canonical_bytes(seal))
        return self.register(normalized)

    def _prepare_bundle_destination(self, path: Path, *, root: Path | None = None) -> None:
        boundary = (root or self.imports_dir).resolve()
        try:
            path.resolve().relative_to(boundary)
        except ValueError as exc:
            raise ProfileRegistryError(f"bundle archive path escapes its root: {path}") from exc
        path.mkdir(parents=True, exist_ok=True)
        current = path
        while True:
            if _is_link_or_reparse(current) or not current.is_dir():
                raise ProfileRegistryError(f"unsafe bundle archive directory: {current}")
            if current.resolve() == boundary:
                break
            if boundary not in current.resolve().parents:
                raise ProfileRegistryError(f"bundle archive path escapes its root: {current}")
            current = current.parent

    def adapt(
        self,
        profile_id: str,
        version: str,
        adapted_snapshot: Mapping[str, Any],
    ) -> ProfileSelection:
        source = self.get(profile_id, version).snapshot
        prepared = drop_historical_qualification_state(adapted_snapshot)
        target = validate_specialist_profile_snapshot(prepared)
        if target['profile_id'] != profile_id:
            raise ProfileRegistryError('profile adaptations cannot change profile_id')
        if target['version'] == version:
            raise ProfileRegistryError('profile adaptations require a new immutable version')
        if target['capability'] != source['capability']:
            raise ProfileRegistryError('profile adaptations cannot silently change capability')
        return self._store(target)

    @staticmethod
    def _write_once(path: Path, content: bytes) -> None:
        if path.exists():
            if path.is_symlink() or not path.is_file():
                raise ProfileRegistryError(f"unsafe registry path: {path}")
            if path.read_bytes() != content:
                raise ProfileRegistryError(f"immutable registry collision: {path}")
            return
        # Keep the sibling temp name short enough for Windows MAX_PATH roots.
        temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                # A hard-link publication is atomic and, unlike replace(),
                # cannot overwrite an identity won by another client process.
                os.link(temporary, path)
            except FileExistsError:
                if path.is_symlink() or not path.is_file():
                    raise ProfileRegistryError(f"unsafe registry path: {path}")
                if path.read_bytes() != content:
                    raise ProfileRegistryError(f"immutable registry collision: {path}")
            except OSError as exc:
                raise ProfileRegistryError(
                    f"cannot atomically publish registry entry {path}: {exc}"
                ) from exc
        finally:
            temporary.unlink(missing_ok=True)

    def _read(self, path: Path) -> dict[str, Any]:
        return self._read_unverified(path)

    def normalize(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Rewrite every registry file to the current canonical form.

        Strips historical ``qualification_state`` and recomputes
        ``content_sha256``. Refuses to run while any catalog run has a
        live lease. ``QUEUED``/``RUNNING`` runs with a null or expired
        lease are ignored orphans and listed in the output. Owner/admin
        CLI only.
        """

        orphans = self._refuse_active_runs()
        rows: list[dict[str, Any]] = []
        table: list[str] = []
        rewritten: list[tuple[Path, bytes, bytes]] = []
        if self.profiles_dir.is_dir():
            with self._lock, _ExclusiveFileLock(self._process_lock_path):
                for path in sorted(self.profiles_dir.glob("profile-*.json")):
                    raw = self._load_registry_object(path)
                    try:
                        canonical = validate_specialist_profile_snapshot(
                            drop_historical_qualification_state(raw)
                        )
                    except Exception as exc:
                        raise ProfileRegistryError(
                            f"cannot normalize {path.name}: {exc}",
                            code="PROFILE_INVALID",
                        ) from exc
                    old_hash = str(raw.get("content_sha256") or "")
                    new_hash = str(canonical["content_sha256"])
                    profile_id = str(canonical["profile_id"])
                    version = str(canonical["version"])
                    new_bytes = _canonical_bytes(canonical)
                    old_bytes = path.read_bytes()
                    changed = old_bytes != new_bytes
                    label = f"{profile_id}@{version}"
                    table.append(
                        f"{label}: {old_hash} -> {new_hash}" if changed else f"{label}: sin cambios"
                    )
                    rows.append(
                        {
                            "profile_id": profile_id,
                            "version": version,
                            "old_content_sha256": old_hash,
                            "new_content_sha256": new_hash,
                            "changed": changed,
                        }
                    )
                    if changed:
                        rewritten.append((path, old_bytes, new_bytes))
                backup_dir = None
                if rewritten and not dry_run:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    backup_root = self.root / "normalize-backup" / stamp
                    backup_root.mkdir(parents=True, exist_ok=True)
                    for path, old_bytes, new_bytes in rewritten:
                        (backup_root / path.name).write_bytes(old_bytes)
                        atomic_write(path, new_bytes)
                    backup_dir = str(backup_root)
        else:
            backup_dir = None
        orphan_rows = [
            {
                "run_id": record.run_id,
                "state": record.state.value,
                "lease_expires_at": record.lease_expires_at,
            }
            for record in orphans
        ]
        for row in orphan_rows:
            expiry = row["lease_expires_at"] or "null"
            table.append(
                f"ignored orphan: {row['run_id']}={row['state']} lease_expires_at={expiry}"
            )
        return {
            "operation": "normalize",
            "dry_run": dry_run,
            "backup_dir": backup_dir,
            "rows": rows,
            "table": table,
            "orphans": orphan_rows,
        }

    def _refuse_active_runs(self) -> list[Any]:
        db_path = self.archive_root / "catalog.sqlite"
        if not db_path.is_file():
            return []
        from .catalog import Catalog

        catalog = Catalog.open_existing(self.archive_root)
        now = datetime.now(timezone.utc)
        active: list[Any] = []
        orphans: list[Any] = []
        for record in catalog.list_visible_runs():
            if record.state not in _ACTIVE_RUN_STATES:
                continue
            if _lease_is_live(record.lease_expires_at, now=now):
                active.append(record)
            else:
                orphans.append(record)
        if not active:
            return orphans
        listed = ", ".join(f"{record.run_id}={record.state.value}" for record in active)
        raise ProfileRegistryError(
            "profiles normalize refuses to run while the catalog has live-leased "
            f"RUNNING or QUEUED runs: {listed}",
            code="REGISTRY_ACTIVE_RUNS",
        )

    @staticmethod
    def _load_registry_object(path: Path) -> dict[str, Any]:
        if path.is_symlink() or not path.is_file():
            raise ProfileRegistryError(f"unsafe registry entry: {path}")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(f"invalid registry entry {path.name}: {exc}") from exc
        if not isinstance(value, dict):
            raise ProfileRegistryError(f"invalid registry entry {path.name}: not an object")
        return value

    @staticmethod
    def _noncanonical_hash_error(path: Path) -> ProfileRegistryError:
        return ProfileRegistryError(
            f"registry entry {path.name} content_sha256 does not match the "
            f"current canonical form; {_NORMALIZE_HINT}",
            code="PROFILE_INVALID",
        )

    @staticmethod
    def _read_unverified(path: Path) -> dict[str, Any]:
        value = ProfileRegistry._load_registry_object(path)
        try:
            normalized = validate_specialist_profile_snapshot(value)
        except Exception as exc:
            if "content_sha256 mismatch" in str(exc):
                raise ProfileRegistry._noncanonical_hash_error(path) from exc
            raise ProfileRegistryError(f"invalid registry entry {path.name}: {exc}") from exc
        if path.name != _identity_name(normalized["profile_id"], normalized["version"]):
            raise ProfileRegistryError(f"registry identity/path mismatch: {path.name}")
        canonical = drop_historical_qualification_state(normalized)
        if str(canonical.get("content_sha256")) != str(normalized["content_sha256"]):
            raise ProfileRegistry._noncanonical_hash_error(path)
        return normalized


__all__ = [
    "ProfileRegistry",
    "ProfileRegistryError",
    "ProfileSelection",
    "inspect_candidate_bundle",
]
