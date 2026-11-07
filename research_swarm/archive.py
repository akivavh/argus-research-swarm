"""Durable neutral run archive with atomic writes and cryptographic sealing."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from .models import ArchiveError, ArchiveSealedError, ResearchRequest, VerificationResult


CANONICALIZATION = "json-sort-keys-compact-utf8-v1"
_VOLATILE_EVENT_FIELDS = frozenset(
    {
        "bound_at",
        "completed_at",
        "consumed_at",
        "created_at",
        "event_hash",
        "finished_at",
        "occurred_at",
        "previous_event_hash",
        "saved_at",
        "started_at",
        "supplied_at",
        "updated_at",
    }
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _semantic_event_value(value: Any) -> Any:
    """Remove wall-clock fields while preserving a transition's identity."""

    if isinstance(value, Mapping):
        return {
            str(key): _semantic_event_value(child)
            for key, child in value.items()
            if str(key) not in _VOLATILE_EVENT_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [_semantic_event_value(child) for child in value]
    return value


def semantic_event_id(
    run_id: str, event_type: str, payload: Mapping[str, Any]
) -> str:
    """Content-address one logical controller transition for replay safety."""

    identity = {
        "run_id": run_id,
        "event_type": event_type.strip(),
        "payload": _semantic_event_value(payload),
    }
    return "evt_sem_" + sha256_bytes(canonical_json(identity))


def atomic_write(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the sibling temp name short enough for Windows MAX_PATH workspaces.
    temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        # Windows denies os.replace while another handle has the destination
        # open (MCP get_research polling checkpoint.v1.json). Retry briefly.
        deadline = time.monotonic() + 2.0
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


class _ExclusiveFileLock:
    def __init__(self, path: Path, timeout: float = 30.0) -> None:
        self.path = path
        self.timeout = timeout
        self.fd: int | None = None

    def __enter__(self) -> "_ExclusiveFileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                os.lseek(self.fd, 0, os.SEEK_SET)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = None
                    raise ArchiveError(f"timed out acquiring archive lock {self.path}")
                time.sleep(0.02)
        # Initialising the lock byte before acquisition races on Windows: two
        # fresh processes can both observe an empty file, then one locks byte
        # zero while the other is still trying to write it.  Locking an empty
        # file is supported; publish the byte only after exclusive ownership.
        try:
            if os.fstat(self.fd).st_size == 0:
                os.lseek(self.fd, 0, os.SEEK_SET)
                os.write(self.fd, b"\0")
                os.fsync(self.fd)
        except OSError as exc:
            self.__exit__()
            raise ArchiveError(f"failed to initialise archive lock {self.path}: {exc}") from exc
        return self

    def __exit__(self, *_: object) -> None:
        if self.fd is not None:
            os.lseek(self.fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


def _is_host_quarantined_raw(relative: str) -> bool:
    """Retained raw bytes, not canonical text or terminal receipts."""

    return relative.startswith("sources/raw/")


def _host_quarantine_entry(relative: str, exc: OSError) -> dict[str, Any]:
    errno = exc.errno
    strerror = exc.strerror or "Invalid argument"
    return {
        "path": relative,
        "access_state": "quarantined_by_host",
        "errno": errno,
        "reason": f"OSError({errno}): {strerror}",
    }


class RunArchive:
    """Filesystem representation of one durable research run."""

    REQUIRED_DIRECTORIES = ("runtime", "provider", "sources", "artifacts", "final")

    def __init__(self, root: str | os.PathLike[str], run_id: str) -> None:
        if not run_id or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-" for char in run_id):
            raise ArchiveError(f"unsafe run_id: {run_id!r}")
        self.root = Path(root).expanduser().resolve()
        self.run_id = run_id
        self.path = self.root / "runs" / run_id
        self.events_path = self.path / "runtime" / "events.v1.jsonl"
        self.seal_path = self.path / "seal-manifest.v1.json"
        self._lock_path = self.path / ".archive.lock"

    @classmethod
    def from_run_dir(cls, run_dir: str | os.PathLike[str]) -> "RunArchive":
        """Wrap an existing run directory, including a copy outside ``root/runs``.

        Catalog archives live at ``<root>/runs/<run_id>``. Offline replay copies
        are often a flat directory of the same files; the read helpers still
        need a ``RunArchive`` whose ``path`` and ``seal_path`` point at that copy.
        """

        path = Path(run_dir).expanduser().resolve()
        if path.parent.name == "runs":
            return cls(path.parent.parent, path.name)
        run_id = path.name
        if not run_id or any(
            char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-"
            for char in run_id
        ):
            raise ArchiveError(f"unsafe run_id: {run_id!r}")
        archive = cls.__new__(cls)
        archive.root = path.parent
        archive.run_id = run_id
        archive.path = path
        archive.events_path = path / "runtime" / "events.v1.jsonl"
        archive.seal_path = path / "seal-manifest.v1.json"
        archive._lock_path = path / ".archive.lock"
        return archive

    @property
    def uri(self) -> str:
        return f"research://runs/{self.run_id}"

    @property
    def sealed(self) -> bool:
        return self.seal_path.is_file()

    def create(
        self,
        request: ResearchRequest | Mapping[str, Any],
        manifest: Mapping[str, Any] | None = None,
    ) -> "RunArchive":
        self.path.mkdir(parents=True, exist_ok=False)
        for directory in self.REQUIRED_DIRECTORIES:
            (self.path / directory).mkdir()
        request_value = request.to_dict() if isinstance(request, ResearchRequest) else dict(request)
        self.write_atomic("request.v1.json", request_value)
        base_manifest = {
            "schema_version": "run-manifest.v1",
            "run_id": self.run_id,
            "archive_uri": self.uri,
            "created_at": utc_now(),
            "canonicalization": CANONICALIZATION,
        }
        if manifest:
            protected = {"schema_version", "run_id", "archive_uri", "created_at", "canonicalization"}
            overlap = protected.intersection(manifest)
            if overlap:
                raise ArchiveError(f"manifest cannot override protected fields: {sorted(overlap)}")
            base_manifest.update(manifest)
        self.write_atomic("manifest.v1.json", base_manifest)
        self.append_event("RUN_CREATED", {"request_sha256": sha256_bytes(canonical_json(request_value))})
        return self

    def _safe_relative(self, relative_path: str | os.PathLike[str]) -> Path:
        raw = str(relative_path).replace("\\", "/")
        posix = PurePosixPath(raw)
        if posix.is_absolute() or not posix.parts or any(part in {"", ".", ".."} for part in posix.parts):
            raise ArchiveError(f"unsafe archive path: {relative_path!r}")
        destination = self.path.joinpath(*posix.parts)
        try:
            destination.resolve().relative_to(self.path.resolve())
        except ValueError as exc:
            raise ArchiveError(f"archive path escapes run: {relative_path!r}") from exc
        return destination

    def write_atomic(self, relative_path: str, value: Any) -> dict[str, Any]:
        if self.sealed:
            raise ArchiveSealedError(f"run {self.run_id} is sealed")
        destination = self._safe_relative(relative_path)
        if destination == self.seal_path or destination == self._lock_path:
            raise ArchiveError("reserved archive path")
        if isinstance(value, bytes):
            content = value
        elif isinstance(value, str):
            content = value.encode("utf-8")
        else:
            content = canonical_json(value) + b"\n"
        self.path.mkdir(parents=True, exist_ok=True)
        with _ExclusiveFileLock(self._lock_path):
            if self.sealed:
                raise ArchiveSealedError(f"run {self.run_id} is sealed")
            atomic_write(destination, content)
        return {
            "path": destination.relative_to(self.path).as_posix(),
            "sha256": sha256_bytes(content),
            "size": len(content),
        }

    def write_once(self, relative_path: str, value: bytes | str) -> dict[str, Any]:
        """Create immutable bytes, or replay only when existing bytes are exact."""

        if self.sealed:
            raise ArchiveSealedError(f"run {self.run_id} is sealed")
        destination = self._safe_relative(relative_path)
        content = value if isinstance(value, bytes) else value.encode("utf-8")
        self.path.mkdir(parents=True, exist_ok=True)
        with _ExclusiveFileLock(self._lock_path):
            return self._write_once_locked(relative_path, content)

    def _write_once_locked(
        self, relative_path: str, content: bytes
    ) -> dict[str, Any]:
        """Internal helper for callers already holding the archive process lock."""

        if self.sealed:
            raise ArchiveSealedError(f"run {self.run_id} is sealed")
        destination = self._safe_relative(relative_path)
        if destination.exists():
            if not destination.is_file() or self._is_link_or_reparse(destination):
                raise ArchiveError(f"immutable archive path is unsafe: {relative_path}")
            if destination.read_bytes() != content:
                raise ArchiveError(
                    f"immutable archive path already has different bytes: {relative_path}"
                )
        else:
            atomic_write(destination, content)
        return {
            "path": destination.relative_to(self.path).as_posix(),
            "sha256": sha256_bytes(content),
            "size": len(content),
        }

    def read_json(self, relative_path: str) -> Any:
        return json.loads(self._safe_relative(relative_path).read_text(encoding="utf-8"))

    def append_event(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        event_id: str | None = None,
        *,
        allow_semantic_replay: bool = False,
    ) -> dict[str, Any]:
        if self.sealed:
            raise ArchiveSealedError(f"run {self.run_id} is sealed")
        if not event_type or not event_type.strip():
            raise ArchiveError("event_type must be non-empty")
        if not isinstance(payload, Mapping):
            raise ArchiveError("event payload must be an object")
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        with _ExclusiveFileLock(self._lock_path):
            return self._append_event_locked(
                event_type,
                payload,
                event_id,
                allow_semantic_replay=allow_semantic_replay,
            )

    def _append_event_locked(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        event_id: str | None = None,
        *,
        allow_semantic_replay: bool = False,
    ) -> dict[str, Any]:
        """Internal helper for callers already holding the archive process lock."""

        if self.sealed:
            raise ArchiveSealedError(f"run {self.run_id} is sealed")
        if event_id is not None and self.events_path.exists():
            # Explicit IDs are used for low-volume durable receipts whose
            # replay must not append a second semantic event. Ordinary
            # high-volume events keep the O(1) tail path below.
            for raw in self.events_path.read_bytes().splitlines():
                if not raw.strip():
                    continue
                try:
                    existing = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ArchiveError("cannot append to a malformed event journal") from exc
                if existing.get("event_id") != event_id:
                    continue
                exact = (
                    existing.get("event_type") == event_type.strip()
                    and existing.get("payload") == dict(payload)
                )
                semantic_replay = (
                    allow_semantic_replay
                    and existing.get("event_type") == event_type.strip()
                    and event_id == semantic_event_id(self.run_id, event_type, payload)
                    and event_id
                    == semantic_event_id(
                        self.run_id,
                        event_type,
                        existing.get("payload", {}),
                    )
                )
                if not exact and not semantic_replay:
                    raise ArchiveError(f"event_id {event_id} was reused with different content")
                return existing
        previous_hash: str | None = None
        sequence = 1
        if self.events_path.exists():
            last_line = self._last_nonempty_line(self.events_path)
            if last_line:
                try:
                    previous = json.loads(last_line)
                    previous_hash = str(previous["event_hash"])
                    sequence = int(previous["sequence"]) + 1
                except (ValueError, KeyError, json.JSONDecodeError) as exc:
                    raise ArchiveError("cannot append to a malformed event journal") from exc
        unsigned = {
            "schema_version": "runtime-event.v1",
            "sequence": sequence,
            "event_id": event_id or f"evt_{uuid.uuid4().hex}",
            "event_type": event_type.strip(),
            "occurred_at": utc_now(),
            "previous_event_hash": previous_hash,
            "payload": dict(payload),
        }
        event = dict(unsigned)
        event["event_hash"] = sha256_bytes(canonical_json(unsigned))
        with self.events_path.open("ab") as handle:
            handle.write(canonical_json(event) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event

    @staticmethod
    def _last_nonempty_line(path: Path, chunk_size: int = 8192) -> bytes | None:
        """Read only the tail required to recover the last non-empty JSONL row."""

        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            buffer = b""
            while position > 0:
                amount = min(chunk_size, position)
                position -= amount
                handle.seek(position)
                buffer = handle.read(amount) + buffer
                lines = buffer.splitlines()
                if position == 0:
                    candidates = lines
                elif len(lines) > 1:
                    candidates = lines[1:]
                else:
                    candidates = []
                for line in reversed(candidates):
                    if line.strip():
                        return line
            return None

    def verify_event_chain(self, *, raw_bytes: bytes | None = None) -> tuple[str, ...]:
        """Validate the on-disk journal or one already captured byte snapshot."""
        errors: list[str] = []
        previous_hash: str | None = None
        expected_sequence = 1
        if raw_bytes is None:
            if not self.events_path.is_file():
                return ("runtime/events.v1.jsonl is missing",)
            raw_bytes = self.events_path.read_bytes()
        for line_number, raw in enumerate(raw_bytes.splitlines(), start=1):
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
                if not isinstance(event, dict):
                    raise TypeError("event must be an object")
                claimed = event.pop("event_hash")
                actual = sha256_bytes(canonical_json(event))
                if claimed != actual:
                    errors.append(f"event {line_number} hash mismatch")
                if event.get("previous_event_hash") != previous_hash:
                    errors.append(f"event {line_number} previous hash mismatch")
                if event.get("sequence") != expected_sequence:
                    errors.append(f"event {line_number} sequence mismatch")
                previous_hash = claimed
                expected_sequence += 1
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                errors.append(f"event {line_number} malformed: {exc}")
        return tuple(errors)

    def host_blocked_raw_sources(self) -> list[dict[str, Any]]:
        """Raw sources whose bytes the host refuses to read. Not hashed."""

        _files, blocked = self._inventory_and_exclusions()
        return blocked

    def _inventory(self) -> list[dict[str, Any]]:
        files, _blocked = self._inventory_and_exclusions()
        return files

    def _inventory_and_exclusions(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        output: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for directory, names, filenames in os.walk(self.path, topdown=True, followlinks=False):
            directory_path = Path(directory)
            for name in list(names):
                candidate = directory_path / name
                if self._is_link_or_reparse(candidate):
                    raise ArchiveError(
                        f"archive contains a symlink/reparse directory: {candidate.relative_to(self.path)}"
                    )
            for name in filenames:
                path = directory_path / name
                if self._is_link_or_reparse(path):
                    raise ArchiveError(
                        f"archive contains a symlink/reparse file: {path.relative_to(self.path)}"
                    )
                if path in {self.seal_path, self._lock_path}:
                    continue
                if not path.is_file():
                    raise ArchiveError(f"archive contains a non-regular file: {path}")
                relative = path.relative_to(self.path).as_posix()
                try:
                    content = path.read_bytes()
                except OSError as exc:
                    if _is_host_quarantined_raw(relative):
                        excluded.append(_host_quarantine_entry(relative, exc))
                        continue
                    raise
                output.append({"path": relative, "size": len(content), "sha256": sha256_bytes(content)})
        output.sort(key=lambda entry: entry["path"])
        excluded.sort(key=lambda entry: entry["path"])
        return output, excluded

    @staticmethod
    def _is_link_or_reparse(path: Path) -> bool:
        info = path.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        return path.is_symlink() or bool(
            attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        )

    def seal(self) -> VerificationResult:
        if self.sealed:
            return self.verify()
        chain_errors = self.verify_event_chain()
        if chain_errors:
            raise ArchiveError("event journal cannot be sealed: " + "; ".join(chain_errors))
        with _ExclusiveFileLock(self._lock_path):
            files, excluded = self._inventory_and_exclusions()
            body = {
                "schema_version": "seal-manifest.v1",
                "run_id": self.run_id,
                "sealed_at": utc_now(),
                "canonicalization": CANONICALIZATION,
                "files": files,
            }
            if excluded:
                body["excluded"] = excluded
            seal = dict(body)
            seal["seal_sha256"] = sha256_bytes(canonical_json(body))
            atomic_write(self.seal_path, canonical_json(seal) + b"\n")
        return self.verify()

    def verify(self) -> VerificationResult:
        errors = list(self.verify_event_chain())
        if not self.seal_path.is_file():
            errors.append("seal-manifest.v1.json is missing")
            return VerificationResult(self.run_id, False, False, tuple(errors), 0, None)
        try:
            seal = json.loads(self.seal_path.read_text(encoding="utf-8"))
            claimed_seal = seal.pop("seal_sha256")
            actual_seal = sha256_bytes(canonical_json(seal))
            if claimed_seal != actual_seal:
                errors.append("seal manifest hash mismatch")
            expected = {entry["path"]: entry for entry in seal["files"]}
            actual = {entry["path"]: entry for entry in self._inventory()}
            excluded_paths = {
                str(entry["path"])
                for entry in seal.get("excluded") or []
                if isinstance(entry, dict)
                and entry.get("access_state") == "quarantined_by_host"
                and isinstance(entry.get("path"), str)
            }
            for missing in sorted(set(expected) - set(actual)):
                errors.append(f"sealed file missing: {missing}")
            for extra in sorted(set(actual) - set(expected) - excluded_paths):
                errors.append(f"unsealed file present: {extra}")
            for relative in sorted(set(expected).intersection(actual)):
                if expected[relative]["sha256"] != actual[relative]["sha256"]:
                    errors.append(f"sealed file hash mismatch: {relative}")
                if expected[relative]["size"] != actual[relative]["size"]:
                    errors.append(f"sealed file size mismatch: {relative}")
            checked = len(expected)
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            errors.append(f"seal manifest malformed: {exc}")
            claimed_seal = None
            checked = 0
        return VerificationResult(
            run_id=self.run_id,
            valid=not errors,
            sealed=True,
            errors=tuple(errors),
            checked_files=checked,
            seal_sha256=claimed_seal,
        )


def anchored_seal_inventory(
    archive: RunArchive, recorded_seal_sha256: str
) -> dict[str, Mapping[str, Any]]:
    """Bind the on-disk seal manifest to a digest recorded *outside* the archive.

    The copy's own ``seal_sha256`` field is never the trusted input. Callers
    must pass the catalog column (or ``result.seal.seal_sha256`` fallback).
    """

    if not isinstance(recorded_seal_sha256, str) or not recorded_seal_sha256.strip():
        raise ArchiveError(
            "recorded seal digest is required; refusing to trust the copy manifest"
        )
    if not archive.seal_path.is_file():
        raise ArchiveError("seal-manifest.v1.json is missing")
    try:
        seal = json.loads(archive.seal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArchiveError(f"seal manifest malformed: {exc}") from exc
    if not isinstance(seal, dict):
        raise ArchiveError("seal manifest malformed")
    claimed = seal.get("seal_sha256")
    body = {key: value for key, value in seal.items() if key != "seal_sha256"}
    body_hash = sha256_bytes(canonical_json(body))
    if body_hash != recorded_seal_sha256:
        raise ArchiveError(
            "SEAL_DIGEST_MISMATCH: recomputed seal manifest digest "
            f"{body_hash} does not match the recorded digest {recorded_seal_sha256}"
        )
    if claimed != body_hash:
        raise ArchiveError("seal manifest hash mismatch")
    files = body.get("files")
    if not isinstance(files, list):
        raise ArchiveError("seal manifest malformed")
    inventory: dict[str, Mapping[str, Any]] = {}
    for entry in files:
        if not isinstance(entry, Mapping) or "path" not in entry:
            raise ArchiveError("seal manifest malformed")
        inventory[str(entry["path"])] = entry
    return inventory


def read_inventoried_bytes(
    archive: RunArchive,
    relative_path: str,
    inventory: Mapping[str, Mapping[str, Any]],
) -> bytes:
    """Read one path and hash *those same bytes* against an already-anchored inventory."""

    destination = archive._safe_relative(relative_path)
    relative = destination.relative_to(archive.path).as_posix()
    entry = inventory.get(relative)
    if entry is None:
        raise ArchiveError(f"path is not in the anchored seal inventory: {relative}")
    try:
        content = destination.read_bytes()
    except FileNotFoundError as exc:
        raise ArchiveError(f"sealed file missing: {relative}") from exc
    if sha256_bytes(content) != entry.get("sha256"):
        raise ArchiveError(f"sealed file hash mismatch: {relative}")
    expected_size = entry.get("size")
    if expected_size is not None and len(content) != expected_size:
        raise ArchiveError(f"sealed file size mismatch: {relative}")
    return content


def read_path_against_recorded_seal(
    archive: RunArchive,
    relative_path: str,
    recorded_seal_sha256: str,
) -> bytes:
    """Read one sealed file against a catalog-held digest.

    Requires inventory membership, an external recorded digest, and a hash of
    the bytes actually returned. Does not call ``verify()`` then re-read.
    """

    inventory = anchored_seal_inventory(archive, recorded_seal_sha256)
    return read_inventoried_bytes(archive, relative_path, inventory)
