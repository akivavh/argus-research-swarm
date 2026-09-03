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

from .archive import RunArchive, _ExclusiveFileLock, canonical_json, sha256_bytes
from .models import (
    PROFILE_QUALIFICATION_STATES,
    Capability,
    validate_profile_ref,
    validate_specialist_profile_snapshot,
)
from .profile_evaluation import PROFILE_QUALIFICATION_EXECUTION_CONTRACT


class ProfileRegistryError(RuntimeError):
    """A profile cannot be stored or selected without weakening provenance."""

    def __init__(self, message: str, code: str = "PROFILE_STORE_ERROR") -> None:
        self.code = code
        super().__init__(message)


_PROMOTION_RECEIPT_SCHEMA = "specialist-profile-promotion-receipt.v1"
_EVALUATION_SCHEMA = "specialist-profile-evaluation.v1"
_HARD_GATES = frozenset(
    {
        "citation_fidelity",
        "critical_claim_support",
        "social_authority",
        "scope_control",
        "provenance_license",
        "trace_model_binding",
    }
)
_IDENTITY_FIELDS = frozenset(
    {"profile_id", "version", "content_sha256", "qualification_state"}
)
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


def promotion_receipt_content_sha256(value: Mapping[str, Any]) -> str:
    """Hash a promotion receipt without its self-describing digest."""

    unsigned = dict(value)
    unsigned.pop("receipt_sha256", None)
    return _semantic_sha256(unsigned)


def _profile_identity(snapshot: Mapping[str, Any]) -> dict[str, str]:
    return {
        "profile_id": str(snapshot["profile_id"]),
        "version": str(snapshot["version"]),
        "content_sha256": str(snapshot["content_sha256"]),
        "qualification_state": str(snapshot["qualification_state"]),
    }


def _method_content(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Return the evaluated method, excluding lifecycle-only metadata."""

    value = deepcopy(dict(snapshot))
    for field in ("version", "content_sha256", "qualification_state", "qualification"):
        value.pop(field, None)
    return value


def _identity_ref(value: Any, *, label: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != _IDENTITY_FIELDS:
        raise ProfileRegistryError(f"{label} has an invalid profile identity shape")
    normalized = {name: value[name] for name in _IDENTITY_FIELDS}
    if not all(isinstance(item, str) and item.strip() for item in normalized.values()):
        raise ProfileRegistryError(f"{label} profile identity values must be strings")
    digest = normalized["content_sha256"]
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ProfileRegistryError(f"{label}.content_sha256 is invalid")
    if normalized["qualification_state"] not in PROFILE_QUALIFICATION_STATES:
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
            "qualification_state": snapshot["qualification_state"],
        }
        if snapshot.get("human_review_required") is True:
            value["human_review_required"] = True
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
        self.receipts_dir = self.root / "promotion-receipts"
        self._lock = threading.RLock()
        self._process_lock_path = self.root / ".profile-registry.lock"
        if ensure_dirs:
            self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.imports_dir.mkdir(parents=True, exist_ok=True)
        self.receipts_dir.mkdir(parents=True, exist_ok=True)

    def register(self, snapshot: Mapping[str, Any]) -> ProfileSelection:
        self._ensure_dirs()
        normalized = validate_specialist_profile_snapshot(snapshot)
        if normalized["qualification_state"] != "CANDIDATE":
            raise ProfileRegistryError(
                "generic registration is restricted to CANDIDATE profiles; "
                "QUALIFIED/PREFERRED require a verified sealed promotion receipt"
            )
        return self._store_nonprofessional(normalized)

    def _store_nonprofessional(self, normalized: Mapping[str, Any]) -> ProfileSelection:
        if normalized["qualification_state"] not in {"CANDIDATE", "RETIRED"}:
            raise ProfileRegistryError("professional profiles require the promotion gate")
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
        states: Iterable[str] | None = None,
    ) -> list[ProfileSelection]:
        if capability is not None:
            try:
                capability = Capability(str(capability)).value
            except ValueError as exc:
                raise ProfileRegistryError(
                    f"unknown capability: {capability}; expected "
                    + ", ".join(sorted(item.value for item in Capability))
                ) from exc
        allowed = set(states) if states is not None else set(PROFILE_QUALIFICATION_STATES)
        if not allowed <= set(PROFILE_QUALIFICATION_STATES):
            raise ProfileRegistryError(
                "states contains an unknown qualification state; expected "
                + ", ".join(sorted(PROFILE_QUALIFICATION_STATES))
            )
        selections: list[ProfileSelection] = []
        if not self.profiles_dir.is_dir():
            return selections
        with self._lock:
            for path in sorted(self.profiles_dir.glob("profile-*.json")):
                snapshot = self._read(path)
                if capability is not None and snapshot["capability"] != capability:
                    continue
                if snapshot["qualification_state"] not in allowed:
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
        states: Iterable[str] | None = None,
    ) -> list[ProfileSelection]:
        """Like list(), but skip half-written files. Unsafe and promotion
        failures still raise so professional tamper stays fail-closed.
        """

        selections: list[ProfileSelection] = []
        if not self.profiles_dir.is_dir():
            return self.list(
                capability=capability, domain=domain, states=states
            )
        if capability is not None:
            try:
                capability = Capability(str(capability)).value
            except ValueError as exc:
                raise ProfileRegistryError(
                    f"unknown capability: {capability}; expected "
                    + ", ".join(sorted(item.value for item in Capability))
                ) from exc
        allowed = set(states) if states is not None else set(PROFILE_QUALIFICATION_STATES)
        if not allowed <= set(PROFILE_QUALIFICATION_STATES):
            raise ProfileRegistryError(
                "states contains an unknown qualification state; expected "
                + ", ".join(sorted(PROFILE_QUALIFICATION_STATES))
            )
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
                if snapshot["qualification_state"] not in allowed:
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
        allowed_states: Iterable[str] = ("QUALIFIED", "PREFERRED"),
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
        states = tuple(str(state) for state in allowed_states)
        if not states or not set(states) <= {"QUALIFIED", "PREFERRED"}:
            raise ProfileRegistryError(
                "runtime selection is restricted to QUALIFIED/PREFERRED profiles"
            )
        available_tools = {str(item) for item in required_tools}
        available_inputs = {str(item) for item in required_inputs}
        effective_day = _selection_day(selection_date)
        if not isinstance(data_class, str) or data_class not in _LEGAL_DATA_CLASSES:
            raise ProfileRegistryError("data_class is not a recognized legal data class")
        all_compatible = self.list(capability=capability_value)
        latest_by_profile: dict[str, ProfileSelection] = {}
        for selection in all_compatible:
            snapshot = selection.snapshot
            previous = latest_by_profile.get(snapshot["profile_id"])
            if previous is None or _version_key(snapshot["version"]) > _version_key(
                previous.snapshot["version"]
            ):
                latest_by_profile[snapshot["profile_id"]] = selection
        retired_profiles = {
            profile_id
            for profile_id, selection in latest_by_profile.items()
            if selection.snapshot["qualification_state"] == "RETIRED"
        }
        ranked: list[tuple[int, int, tuple[tuple[int, Any], ...], str, ProfileSelection]] = []
        for selection in all_compatible:
            snapshot = selection.snapshot
            if (
                snapshot["qualification_state"] not in states
                or snapshot["profile_id"] in retired_profiles
            ):
                continue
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
            state_rank = 2 if snapshot["qualification_state"] == "PREFERRED" else 1
            ranked.append(
                (
                    state_rank,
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
        normalized = validate_specialist_profile_snapshot(snapshot)
        if normalized["qualification_state"] != "CANDIDATE":
            raise ProfileRegistryError("external imports must enter as CANDIDATE")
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
        """Seal a canonical external method bundle and register it as CANDIDATE.

        The input directory is a deliberately small, explicit rebase bundle,
        not an upstream repository checkout.  Every file must be inventoried by
        ``manifest.v1.json`` and remain byte-stable while it is captured.
        """

        normalized = validate_specialist_profile_snapshot(snapshot)
        if normalized["qualification_state"] != "CANDIDATE":
            raise ProfileRegistryError("external bundle imports must enter as CANDIDATE")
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
        return self._transition(
            profile_id,
            version,
            adapted_snapshot,
            from_states={"CANDIDATE", "QUALIFIED", "PREFERRED"},
            to_state="CANDIDATE",
        )

    def qualify(
        self,
        profile_id: str,
        version: str,
        qualified_snapshot: Mapping[str, Any],
        receipt: Mapping[str, Any] | None = None,
    ) -> ProfileSelection:
        return self._promote(
            profile_id,
            version,
            qualified_snapshot,
            from_states={"CANDIDATE"},
            to_state="QUALIFIED",
            receipt=receipt,
        )

    def prefer(
        self,
        profile_id: str,
        version: str,
        preferred_snapshot: Mapping[str, Any],
        receipt: Mapping[str, Any] | None = None,
    ) -> ProfileSelection:
        return self._promote(
            profile_id,
            version,
            preferred_snapshot,
            from_states={"QUALIFIED"},
            to_state="PREFERRED",
            receipt=receipt,
        )

    def retire(
        self,
        profile_id: str,
        version: str,
        retired_snapshot: Mapping[str, Any],
    ) -> ProfileSelection:
        return self._transition(
            profile_id,
            version,
            retired_snapshot,
            from_states={"CANDIDATE", "QUALIFIED", "PREFERRED"},
            to_state="RETIRED",
        )

    def _transition(
        self,
        profile_id: str,
        version: str,
        replacement: Mapping[str, Any],
        *,
        from_states: set[str],
        to_state: str,
    ) -> ProfileSelection:
        source = self.get(profile_id, version).snapshot
        if source["qualification_state"] not in from_states:
            raise ProfileRegistryError(
                f"cannot transition {source['qualification_state']} to {to_state}"
            )
        target = validate_specialist_profile_snapshot(replacement)
        if target["profile_id"] != profile_id:
            raise ProfileRegistryError("profile transitions cannot change profile_id")
        if target["version"] == version:
            raise ProfileRegistryError("profile transitions require a new immutable version")
        if target["qualification_state"] != to_state:
            raise ProfileRegistryError(f"transition target must be {to_state}")
        if target["capability"] != source["capability"]:
            raise ProfileRegistryError("profile transitions cannot silently change capability")
        if to_state == "RETIRED":
            if _method_content(target) != _method_content(source):
                raise ProfileRegistryError("retirement cannot silently change the evaluated method")
            if target["qualification"] != source["qualification"]:
                raise ProfileRegistryError(
                    "retirement cannot rewrite qualification evidence or metadata"
                )
        return self._store_nonprofessional(target)

    def _promote(
        self,
        profile_id: str,
        version: str,
        replacement: Mapping[str, Any],
        *,
        from_states: set[str],
        to_state: str,
        receipt: Mapping[str, Any] | None,
    ) -> ProfileSelection:
        source = self.get(profile_id, version).snapshot
        if source["qualification_state"] not in from_states:
            raise ProfileRegistryError(
                f"cannot transition {source['qualification_state']} to {to_state}"
            )
        target = validate_specialist_profile_snapshot(replacement)
        if target["profile_id"] != profile_id:
            raise ProfileRegistryError("profile transitions cannot change profile_id")
        if target["version"] == version:
            raise ProfileRegistryError("profile transitions require a new immutable version")
        if target["qualification_state"] != to_state:
            raise ProfileRegistryError(f"transition target must be {to_state}")
        if _method_content(target) != _method_content(source):
            raise ProfileRegistryError(
                "professional promotion cannot change the evaluated method; adapt to a new "
                "CANDIDATE and qualify that exact version"
            )
        if receipt is None:
            raise ProfileRegistryError(
                f"{to_state} promotion requires a verified sealed promotion receipt"
            )
        normalized_receipt = self._validate_promotion_receipt(
            receipt,
            source=source,
            target=target,
            seen=set(),
        )
        profile_path = self.profiles_dir / _identity_name(
            target["profile_id"], target["version"]
        )
        receipt_path = self.receipts_dir / _identity_name(
            target["profile_id"], target["version"]
        )
        self._ensure_dirs()
        with self._lock, _ExclusiveFileLock(self._process_lock_path):
            # Publish the receipt first.  A crash may leave an inert orphan,
            # but can never leave a selectable professional without evidence.
            self._write_once(receipt_path, _canonical_bytes(normalized_receipt))
            self._write_once(profile_path, _canonical_bytes(target))
        return ProfileSelection(target)

    def _validate_promotion_receipt(
        self,
        value: Mapping[str, Any],
        *,
        source: Mapping[str, Any],
        target: Mapping[str, Any],
        seen: set[tuple[str, str, str]],
    ) -> dict[str, Any]:
        try:
            receipt = json.loads(canonical_json(value))
        except (TypeError, ValueError) as exc:
            raise ProfileRegistryError(f"promotion receipt is not JSON-safe: {exc}") from exc
        required = {
            "schema_version",
            "transition",
            "source_profile",
            "target_profile",
            "evaluation_artifact",
            "receipt_sha256",
        }
        if not isinstance(receipt, dict) or set(receipt) != required:
            raise ProfileRegistryError("promotion receipt has an invalid shape")
        if receipt["schema_version"] != _PROMOTION_RECEIPT_SCHEMA:
            raise ProfileRegistryError("promotion receipt schema_version is invalid")
        expected_transition = (
            "QUALIFY" if target["qualification_state"] == "QUALIFIED" else "PREFER"
        )
        if receipt["transition"] != expected_transition:
            raise ProfileRegistryError(
                f"promotion receipt transition must be {expected_transition}"
            )
        if _identity_ref(receipt["source_profile"], label="source_profile") != _profile_identity(
            source
        ):
            raise ProfileRegistryError("promotion receipt is not bound to the exact source profile")
        if _identity_ref(receipt["target_profile"], label="target_profile") != _profile_identity(
            target
        ):
            raise ProfileRegistryError("promotion receipt is not bound to the exact target profile")
        claimed = receipt["receipt_sha256"]
        if not isinstance(claimed, str) or claimed != promotion_receipt_content_sha256(receipt):
            raise ProfileRegistryError("promotion receipt_sha256 mismatch")
        evaluation, archive, seal = self._load_sealed_evaluation(
            receipt["evaluation_artifact"]
        )
        self._validate_evaluation(
            evaluation,
            archive=archive,
            seal=seal,
            source=source,
            target=target,
            transition=expected_transition,
            seen=seen,
        )
        return receipt

    def _load_sealed_evaluation(
        self, value: Any
    ) -> tuple[dict[str, Any], RunArchive, Mapping[str, Any]]:
        required = {"run_id", "artifact_path", "artifact_sha256", "seal_sha256"}
        if not isinstance(value, Mapping) or set(value) != required:
            raise ProfileRegistryError("evaluation_artifact has an invalid shape")
        if not all(
            isinstance(value[name], str) and value[name].strip() for name in required
        ):
            raise ProfileRegistryError("evaluation_artifact values must be non-empty strings")
        archive = RunArchive(self.archive_root, str(value["run_id"]))
        verification = archive.verify()
        if not verification.valid or not verification.sealed:
            details = "; ".join(verification.errors) or "archive is not sealed"
            raise ProfileRegistryError(
                f"qualification evaluation run is not valid: {details}"
            )
        if verification.seal_sha256 != value["seal_sha256"]:
            raise ProfileRegistryError("qualification evaluation seal_sha256 mismatch")
        try:
            seal = json.loads(archive.seal_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(
                f"qualification evaluation seal is unreadable: {exc}"
            ) from exc
        artifact_ref = {
            "path": value["artifact_path"],
            "sha256": value["artifact_sha256"],
        }
        payload = self._sealed_member(archive, seal, artifact_ref, "evaluation_artifact")
        try:
            evaluation = json.loads(payload.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(
                f"qualification evaluation artifact is invalid JSON: {exc}"
            ) from exc
        if not isinstance(evaluation, dict):
            raise ProfileRegistryError("qualification evaluation artifact must be an object")
        return evaluation, archive, seal

    @staticmethod
    def _sealed_member(
        archive: RunArchive,
        seal: Mapping[str, Any],
        value: Any,
        label: str,
    ) -> bytes:
        if not isinstance(value, Mapping) or set(value) != {"path", "sha256"}:
            raise ProfileRegistryError(f"{label} has an invalid artifact reference")
        raw_path = value["path"]
        claimed_hash = value["sha256"]
        if not isinstance(raw_path, str) or not isinstance(claimed_hash, str):
            raise ProfileRegistryError(f"{label} artifact reference values must be strings")
        path_parts = PurePosixPath(raw_path.replace("\\", "/"))
        if (
            path_parts.is_absolute()
            or not path_parts.parts
            or any(part in {"", ".", ".."} for part in path_parts.parts)
        ):
            raise ProfileRegistryError(f"{label} contains an unsafe artifact path")
        entries = seal.get("files")
        if not isinstance(entries, list):
            raise ProfileRegistryError("qualification seal file inventory is invalid")
        indexed = {
            item.get("path"): item
            for item in entries
            if isinstance(item, Mapping) and isinstance(item.get("path"), str)
        }
        entry = indexed.get(path_parts.as_posix())
        if not isinstance(entry, Mapping) or entry.get("sha256") != claimed_hash:
            raise ProfileRegistryError(f"{label} is not bound to the sealed file inventory")
        path = archive.path.joinpath(*path_parts.parts)
        try:
            path.resolve().relative_to(archive.path.resolve())
        except ValueError as exc:
            raise ProfileRegistryError(f"{label} artifact path escapes its run") from exc
        if path.is_symlink() or not path.is_file():
            raise ProfileRegistryError(f"{label} artifact path is unsafe or missing")
        payload = path.read_bytes()
        if sha256_bytes(payload) != claimed_hash or len(payload) != entry.get("size"):
            raise ProfileRegistryError(f"{label} artifact bytes do not match the seal")
        return payload

    def _validate_evaluation(
        self,
        evaluation: Mapping[str, Any],
        *,
        archive: RunArchive,
        seal: Mapping[str, Any],
        source: Mapping[str, Any],
        target: Mapping[str, Any],
        transition: str,
        seen: set[tuple[str, str, str]],
    ) -> None:
        required = {
            "schema_version",
            "evaluation_kind",
            "run_id",
            "source_profile",
            "comparison_profiles",
            "qualification_binding",
            "workload_ids",
            "binding_artifacts",
            "hard_gates",
            "objective",
            "metrics",
            "known_failures",
            "decision_reason",
            "decision",
            "winner_profile",
        }
        if set(evaluation) != required:
            raise ProfileRegistryError("qualification evaluation has an invalid shape")
        expected_kind = "QUALIFICATION" if transition == "QUALIFY" else "HEAD_TO_HEAD"
        if evaluation["schema_version"] != _EVALUATION_SCHEMA:
            raise ProfileRegistryError("qualification evaluation schema_version is invalid")
        if evaluation["evaluation_kind"] != expected_kind:
            raise ProfileRegistryError(f"qualification evaluation kind must be {expected_kind}")
        if evaluation["run_id"] != archive.run_id:
            raise ProfileRegistryError("qualification evaluation run_id mismatch")
        source_ref = _identity_ref(
            evaluation["source_profile"], label="evaluation.source_profile"
        )
        if source_ref != _profile_identity(source):
            raise ProfileRegistryError("qualification evaluation is not bound to the source profile")
        winner_ref = _identity_ref(
            evaluation["winner_profile"], label="evaluation.winner_profile"
        )
        if winner_ref != source_ref:
            raise ProfileRegistryError("qualification evaluation does not name the source as winner")

        binding = evaluation["qualification_binding"]
        if binding != target["qualification"]["qualification_binding"]:
            raise ProfileRegistryError("qualification evaluation binding does not match target")
        if transition == "PREFER" and binding != source["qualification"]["qualification_binding"]:
            raise ProfileRegistryError("head-to-head changed the source qualification binding")
        artifacts = evaluation["binding_artifacts"]
        if not isinstance(artifacts, Mapping) or set(artifacts) != {
            "evidence_kernel",
            "tool_contract",
            "benchmark_pack",
        }:
            raise ProfileRegistryError("qualification binding_artifacts has an invalid shape")
        kernel_bytes = self._sealed_member(
            archive, seal, artifacts["evidence_kernel"], "evidence_kernel"
        )
        tool_bytes = self._sealed_member(
            archive, seal, artifacts["tool_contract"], "tool_contract"
        )
        benchmark_bytes = self._sealed_member(
            archive, seal, artifacts["benchmark_pack"], "benchmark_pack"
        )
        if sha256_bytes(kernel_bytes) != binding["kernel_sha256"]:
            raise ProfileRegistryError("qualification kernel hash does not match sealed bytes")
        if sha256_bytes(tool_bytes) != binding["tool_contract_sha256"]:
            raise ProfileRegistryError(
                "qualification tool contract hash does not match sealed bytes"
            )
        if sha256_bytes(benchmark_bytes) != binding["benchmark_pack"]["content_sha256"]:
            raise ProfileRegistryError(
                "qualification benchmark pack hash does not match sealed bytes"
            )
        if _semantic_sha256(source["output_schema"]) != binding["output_schema_sha256"]:
            raise ProfileRegistryError("qualification output schema hash does not match the profile")
        if binding["scope"].get("domain") != source["domain"]:
            raise ProfileRegistryError("qualification scope domain does not match the profile")
        try:
            tool_contract = json.loads(tool_bytes.decode("utf-8"))
            benchmark = json.loads(benchmark_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(
                f"qualification binding artifact is invalid JSON: {exc}"
            ) from exc
        if binding["tool_contract_version"] == "profile-qualification-execution.v1":
            expected_tool_contract = PROFILE_QUALIFICATION_EXECUTION_CONTRACT
        else:
            # Historical qualified snapshots remain verifiable under their
            # original WEB-only contract. New U3 qualification writes the
            # composed acquisition-WEB/analysis-NONE contract above.
            expected_tool_contract = {
                "version": binding["tool_contract_version"],
                "allowed_tools": ["WebSearch", "WebFetch"],
                "reasoning_effort": "provider_default",
                "subagents": False,
            }
        if tool_contract != expected_tool_contract:
            raise ProfileRegistryError(
                "sealed tool contract is not the qualification contract named by the binding"
            )
        contract_tools = (
            tool_contract["acquisition"]["allowed_tools"]
            if binding["tool_contract_version"] == "profile-qualification-execution.v1"
            else tool_contract["allowed_tools"]
        )
        if not set(source["required_tools"]) <= set(contract_tools):
            raise ProfileRegistryError("profile requires tools outside the sealed tool contract")
        if not isinstance(benchmark, Mapping):
            raise ProfileRegistryError("sealed benchmark pack must be an object")
        pack_binding = binding["benchmark_pack"]
        if (
            set(benchmark) != {"schema_version", "pack_id", "version", "workloads"}
            or benchmark.get("schema_version")
            != "specialist-profile-benchmark-pack.v1"
        ):
            raise ProfileRegistryError("sealed specialist benchmark pack has an invalid shape")
        if benchmark.get("pack_id") != pack_binding["pack_id"] or benchmark.get(
            "version"
        ) != pack_binding["version"]:
            raise ProfileRegistryError(
                "sealed benchmark identity does not match qualification binding"
            )
        benchmark_workloads = benchmark.get("workloads")
        if not isinstance(benchmark_workloads, list) or not benchmark_workloads:
            raise ProfileRegistryError("sealed benchmark pack has no workloads")
        workload_fields = {
            "workload_id",
            "question",
            "deliverable",
            "capability",
            "objective",
        }
        if any(
            not isinstance(item, Mapping)
            or set(item) != workload_fields
            or any(
                not isinstance(item[name], str) or not item[name].strip()
                for name in workload_fields
            )
            or item["capability"] != source["capability"]
            for item in benchmark_workloads
        ):
            raise ProfileRegistryError("sealed specialist benchmark workloads are invalid")
        benchmark_ids = [item["workload_id"] for item in benchmark_workloads]
        workloads = evaluation["workload_ids"]
        if (
            not isinstance(workloads, list)
            or not workloads
            or any(not isinstance(item, str) or not item.strip() for item in workloads)
            or len(workloads) != len(set(workloads))
            or workloads != benchmark_ids
        ):
            raise ProfileRegistryError(
                "evaluation workloads do not match the sealed benchmark pack"
            )

        hard_gates = evaluation["hard_gates"]
        if (
            not isinstance(hard_gates, Mapping)
            or set(hard_gates) != _HARD_GATES
            or any(value is not True for value in hard_gates.values())
        ):
            raise ProfileRegistryError("every required qualification hard gate must pass")
        objective = evaluation["objective"]
        if not isinstance(objective, Mapping) or set(objective) != {
            "baseline_score",
            "treatment_score",
            "minimum_material_gain",
            "direction",
        }:
            raise ProfileRegistryError("qualification objective has an invalid shape")
        numbers = [
            objective["baseline_score"],
            objective["treatment_score"],
            objective["minimum_material_gain"],
        ]
        if any(
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
            for item in numbers
        ):
            raise ProfileRegistryError("qualification objective scores must be finite numbers")
        minimum = float(objective["minimum_material_gain"])
        if minimum <= 0:
            raise ProfileRegistryError("minimum_material_gain must be positive")
        if objective["direction"] == "higher_is_better":
            gain = float(objective["treatment_score"]) - float(objective["baseline_score"])
        elif objective["direction"] == "lower_is_better":
            gain = float(objective["baseline_score"]) - float(objective["treatment_score"])
        else:
            raise ProfileRegistryError("qualification objective direction is invalid")
        if gain < minimum:
            raise ProfileRegistryError("qualification did not demonstrate the material gain")
        if evaluation["decision"] != transition:
            raise ProfileRegistryError(f"qualification evaluation decision must be {transition}")
        if not isinstance(evaluation["metrics"], Mapping):
            raise ProfileRegistryError("qualification evaluation metrics must be an object")
        known_failures = evaluation["known_failures"]
        if not isinstance(known_failures, list) or any(
            not isinstance(item, str) or not item.strip() for item in known_failures
        ):
            raise ProfileRegistryError("qualification evaluation known_failures is invalid")
        reason = evaluation["decision_reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ProfileRegistryError("qualification evaluation decision_reason is required")

        comparisons = evaluation["comparison_profiles"]
        if not isinstance(comparisons, list):
            raise ProfileRegistryError("qualification comparison_profiles must be an array")
        run_uri = f"research://runs/{archive.run_id}"
        if transition == "QUALIFY":
            if comparisons:
                raise ProfileRegistryError("baseline qualification cannot claim profile comparators")
            expected_qualification = {
                "workload_ids": workloads,
                "run_ids": [archive.run_id],
                "metrics": dict(evaluation["metrics"]),
                "known_failures": known_failures,
                "decision_reason": reason.strip(),
                "qualification_binding": binding,
                "head_to_head_refs": [],
            }
        else:
            if not comparisons:
                raise ProfileRegistryError("PREFERRED requires at least one head-to-head comparator")
            comparison_refs = [
                _identity_ref(item, label="evaluation.comparison_profiles")
                for item in comparisons
            ]
            if len({item["content_sha256"] for item in comparison_refs}) != len(comparison_refs):
                raise ProfileRegistryError("head-to-head comparator profiles must be distinct")
            if any(item == source_ref for item in comparison_refs):
                raise ProfileRegistryError("head-to-head cannot compare a profile with itself")
            for item in comparison_refs:
                if item["qualification_state"] != "QUALIFIED":
                    raise ProfileRegistryError("head-to-head comparators must be QUALIFIED")
                comparator = self._load_profile_identity(item, seen=seen)
                if comparator["qualification"]["qualification_binding"] != binding:
                    raise ProfileRegistryError(
                        "head-to-head comparator binding is not equivalent"
                    )
            expected_qualification = {
                "workload_ids": list(
                    dict.fromkeys(source["qualification"]["workload_ids"] + workloads)
                ),
                "run_ids": list(
                    dict.fromkeys(source["qualification"]["run_ids"] + [archive.run_id])
                ),
                "metrics": {
                    "qualification": source["qualification"]["metrics"],
                    "head_to_head": dict(evaluation["metrics"]),
                },
                "known_failures": list(
                    dict.fromkeys(source["qualification"]["known_failures"] + known_failures)
                ),
                "decision_reason": reason.strip(),
                "qualification_binding": binding,
                "head_to_head_refs": list(
                    dict.fromkeys(source["qualification"]["head_to_head_refs"] + [run_uri])
                ),
            }
        if target["qualification"] != expected_qualification:
            raise ProfileRegistryError(
                "target qualification metadata is not derived exactly from sealed evaluation evidence"
            )

    def _load_profile_identity(
        self,
        profile_ref: Mapping[str, Any],
        *,
        seen: set[tuple[str, str, str]],
    ) -> dict[str, Any]:
        normalized_ref = _identity_ref(profile_ref, label="profile_ref")
        path = self.profiles_dir / _identity_name(
            normalized_ref["profile_id"], normalized_ref["version"]
        )
        if not path.exists():
            raise ProfileRegistryError(
                f"head-to-head profile is not registered: "
                f"{normalized_ref['profile_id']}@{normalized_ref['version']}"
            )
        snapshot = self._read_unverified(path)
        if _profile_identity(snapshot) != normalized_ref:
            raise ProfileRegistryError("registered profile does not match head-to-head identity")
        if snapshot["qualification_state"] in {"QUALIFIED", "PREFERRED"}:
            self._verify_stored_promotion(snapshot, seen=seen)
        return snapshot

    def _verify_stored_promotion(
        self,
        snapshot: Mapping[str, Any],
        *,
        seen: set[tuple[str, str, str]],
    ) -> None:
        key = (
            str(snapshot["profile_id"]),
            str(snapshot["version"]),
            str(snapshot["content_sha256"]),
        )
        if key in seen:
            raise ProfileRegistryError("promotion evidence contains a profile cycle")
        seen.add(key)
        try:
            receipt_path = self.receipts_dir / _identity_name(
                snapshot["profile_id"], snapshot["version"]
            )
            receipt = self._read_receipt(receipt_path)
            source_ref = _identity_ref(receipt.get("source_profile"), label="source_profile")
            source = self._load_profile_identity(source_ref, seen=seen)
            self._validate_promotion_receipt(
                receipt,
                source=source,
                target=snapshot,
                seen=seen,
            )
        finally:
            seen.remove(key)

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
        normalized = self._read_unverified(path)
        if normalized["qualification_state"] in {"QUALIFIED", "PREFERRED"}:
            self._verify_stored_promotion(normalized, seen=set())
        return normalized

    @staticmethod
    def _read_unverified(path: Path) -> dict[str, Any]:
        if path.is_symlink() or not path.is_file():
            raise ProfileRegistryError(f"unsafe registry entry: {path}")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(f"invalid registry entry {path.name}: {exc}") from exc
        try:
            normalized = validate_specialist_profile_snapshot(value)
        except Exception as exc:
            raise ProfileRegistryError(f"invalid registry entry {path.name}: {exc}") from exc
        if path.name != _identity_name(normalized["profile_id"], normalized["version"]):
            raise ProfileRegistryError(f"registry identity/path mismatch: {path.name}")
        return normalized

    @staticmethod
    def _read_receipt(path: Path) -> dict[str, Any]:
        if path.is_symlink() or not path.is_file():
            raise ProfileRegistryError(f"verified promotion receipt is missing or unsafe: {path.name}")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProfileRegistryError(f"invalid promotion receipt {path.name}: {exc}") from exc
        if not isinstance(value, dict):
            raise ProfileRegistryError(f"invalid promotion receipt {path.name}: expected object")
        return value


__all__ = [
    "ProfileRegistry",
    "ProfileRegistryError",
    "ProfileSelection",
    "inspect_candidate_bundle",
    "promotion_receipt_content_sha256",
]
