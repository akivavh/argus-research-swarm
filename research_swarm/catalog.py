"""Shared SQLite catalog, leases, outbox, FTS, and external archive index.

SQLite is an operational index, not the only source of truth for native runs:
each run also owns a reconstructible filesystem archive.  The database uses WAL
and short ``BEGIN IMMEDIATE`` transactions so independent stdio clients can
coordinate without a resident daemon.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from .archive import (
    RunArchive,
    _ExclusiveFileLock,
    atomic_write,
    canonical_json,
    sha256_bytes,
    utc_now,
)
from .engine_identity import (
    capture_engine_identity,
    load_engine_identity,
    receipt_engine,
    write_engine_identity,
)
from .intake import validate_research_request
from .local_sources import (
    FrozenLocalSourceBundle,
    load_local_source_bundle,
    write_local_source_bundle,
)
from .models import (
    AccessDeniedError,
    ArchiveError,
    BranchAttempt,
    BranchStatus,
    Capability,
    CatalogError,
    EvidenceBranch,
    IdempotencyConflict,
    Lease,
    LeaseConflict,
    MutationReservation,
    PendingInputRequest,
    ResearchInputBinding,
    RunNotFoundError,
    RunRecord,
    RunState,
    StaleFencingToken,
    TERMINAL_RUN_STATES,
    VerificationResult,
    Visibility,
    specialist_profile_content_sha256,
    validate_branch_attempt,
    validate_evidence_branch,
    validate_pending_input_request,
    validate_research_input_binding,
    validate_specialist_profile_snapshot,
)


_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_BRANCH_TERMINAL = {BranchStatus.MERGED.value, BranchStatus.BLOCKED.value, BranchStatus.STOPPED.value}
_ATTEMPT_TERMINAL = {"COMPLETED", "FAILED", "AMBIGUOUS", "BLOCKED_MODEL_OR_TRACE", "CANCELLED"}
_BRANCH_TRANSITIONS = {
    "PENDING": {"LEASED", "BLOCKED", "STOPPED"},
    "LEASED": {"RUNNING", "PENDING", "BLOCKED", "STOPPED"},
    "RUNNING": {"WAITING_FOR_INPUT", "MERGED", "BLOCKED", "STOPPED"},
    "WAITING_FOR_INPUT": {"PENDING", "LEASED", "BLOCKED", "STOPPED"},
}
_ATTEMPT_TRANSITIONS = {
    "PLANNED": {"RUNNING", "FAILED", "CANCELLED", "BLOCKED_MODEL_OR_TRACE"},
    "RUNNING": {"COMPLETED", "FAILED", "AMBIGUOUS", "CANCELLED", "BLOCKED_MODEL_OR_TRACE"},
}
_RUN_TRANSITIONS = {
    "QUEUED": {"RUNNING", "WAITING_FOR_INPUT", "CANCELLED", "BLOCKED", "FAILED"},
    "RUNNING": {"WAITING_FOR_INPUT", "PAUSED", "COMPLETED", "FAILED", "BLOCKED", "CANCELLED"},
    "WAITING_FOR_INPUT": {"RUNNING", "FAILED", "BLOCKED", "CANCELLED"},
    "PAUSED": {"RUNNING", "FAILED", "BLOCKED", "CANCELLED"},
}
_CLASSIFICATIONS = {"public", "internal", "sensitive", "restricted"}
_CAPACITY_LEVELS = (1, 2, 4, 8)
_CAPACITY_PROVIDER = "grok-cli"
_CAPACITY_REQUESTED_MODEL = "grok-4.6"
_CAPACITY_RESOLVED_MODEL = "grok-4.6"
_CAPACITY_BACKEND_MODEL = "grok-4.6-build"
_CAPACITY_WORKLOAD_FIELDS = frozenset(
    {"workload_id", "question", "deliverable", "capability", "objective"}
)
_CAPACITY_TOOL_CONTRACT = {
    "version": "web-tools.v1",
    "allowed_tools": ["WebSearch", "WebFetch"],
}
_CAPACITY_TOOL_CONTRACT_V2 = {
    "version": "web-tools.v2",
    "allowed_tools": ["WebSearch", "WebFetch", "XSearch"],
}
_CAPACITY_CONFIG_FIELDS = frozenset(
    {"tool_contract", "reasoning_effort", "subagents"}
)

_BRANCH_IDENTITY_FIELDS = {
    "schema_version",
    "branch_id",
    "parent_branch_id",
    "capability",
    "objective",
    "root_claim_id",
    "spawned_from_source_id",
    "origin_event_id",
    "idempotency_key",
    "proposed_by",
}
_ATTEMPT_IDENTITY_FIELDS = {
    "schema_version",
    "attempt_id",
    "branch_id",
    "session_id",
    "requested_model",
    "worker_id",
    "role",
    "topology_mode",
    "retry_of_attempt_id",
    "idempotency_key",
    "profile_ref",
}


def _identity_changed(
    current: Mapping[str, Any], incoming: Mapping[str, Any], fields: set[str]
) -> bool:
    return any(current.get(key) != incoming.get(key) for key in fields)


def _terminal_attempt_enrichment(current: Mapping[str, Any], incoming: Mapping[str, Any]) -> bool:
    """Allow a completed retrieval receipt to gain its later merge outcome.

    Retrieval writes COMPLETED with staged=True. Merge then writes staged=False
    and branch_status, or CLIENT_SELECTED isolation annotates merge_error onto
    that same retrieval. The retrieval identity stays frozen.
    """

    immutable = {
        "schema_version",
        "attempt_id",
        "branch_id",
        "session_id",
        "requested_model",
        "resolved_model",
        "status",
        "receipt",
        "trace",
        "worker_id",
        "role",
        "topology_mode",
        "started_at",
        "retry_of_attempt_id",
        "idempotency_key",
    }
    if any(current.get(key) != incoming.get(key) for key in immutable):
        return False
    current_receipts = list(current.get("tool_receipts") or [])
    incoming_receipts = list(incoming.get("tool_receipts") or [])
    if incoming_receipts[: len(current_receipts)] != current_receipts:
        return False
    current_outcome = current.get("outcome")
    incoming_outcome = incoming.get("outcome")
    if current_outcome == incoming_outcome:
        return current.get("finished_at") in {None, incoming.get("finished_at")}
    if not isinstance(current_outcome, Mapping) or not isinstance(incoming_outcome, Mapping):
        return False
    if current_outcome.get("staged") is not True:
        return False
    if incoming_outcome.get("staged") not in {True, False}:
        return False
    return all(
        key == "staged" or incoming_outcome.get(key) == value
        for key, value in current_outcome.items()
    )


def default_archive_root() -> Path:
    configured = os.environ.get("RESEARCH_SWARM_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return (Path(base) / "ResearchSwarm").resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return (Path(xdg) / "research-swarm").resolve()
    return (Path.home() / ".local" / "share" / "research-swarm").resolve()


def _ulid(prefix: str = "rs") -> str:
    milliseconds = int(time.time() * 1000)
    random_bits = int.from_bytes(secrets.token_bytes(10), "big")
    value = (milliseconds << 80) | random_bits
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return f"{prefix}_{''.join(reversed(chars))}"


def _json(value: Any) -> str:
    return canonical_json(value).decode("utf-8")


def _decode(value: str | None) -> Any:
    return json.loads(value) if value is not None else None


def _parse_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _storage_name(identifier: str, prefix: str) -> str:
    """Filesystem-safe stable name; logical identifiers stay inside JSON."""

    return f"{prefix}-{hashlib.sha256(identifier.encode('utf-8')).hexdigest()[:32]}.json"


def _profile_snapshot_artifact_id(profile_id: str, version: str) -> str:
    digest = hashlib.sha256(f"{profile_id}\0{version}".encode("utf-8")).hexdigest()[:32]
    return f"specialist-profile-{digest}"


def _profile_selection_artifact_id(attempt_id: str) -> str:
    digest = hashlib.sha256(attempt_id.encode("utf-8")).hexdigest()[:32]
    return f"profile-selection-{digest}"


def capacity_benchmark_pack_sha256(pack: Mapping[str, Any]) -> str:
    """Return the semantic seal of a capacity benchmark pack."""

    body = dict(pack)
    body.pop("pack_sha256", None)
    return sha256_bytes(canonical_json(body))


def capacity_tool_contract(value: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Select one exact historical/native grant; this grants no permission."""
    selected = _CAPACITY_TOOL_CONTRACT if value is None else value
    if selected not in (_CAPACITY_TOOL_CONTRACT, _CAPACITY_TOOL_CONTRACT_V2):
        raise CatalogError("capacity tool_contract must be exact web-tools.v1 or web-tools.v2")
    return json.loads(canonical_json(selected))


def _capacity_v2_evidence_errors(receipt: Mapping[str, Any]) -> list[str]:
    """Check the live adapter's retained X-call/web-capture binding, not help."""
    from .provider import GROK_X_SEARCH_VARIANTS

    proof = receipt.get("capacity_tool_evidence")
    if (not isinstance(proof, Mapping) or set(proof) != {"tool_contract", "x_calls", "web_captures", "native_trace", "native_members"}
        or proof.get("tool_contract") != _CAPACITY_TOOL_CONTRACT_V2):
        return ["v2 requires retained native X calls and web captures"]
    members = proof["native_members"]
    expected_members = {"metadata": "export_metadata.json", "history": "chat_history.jsonl", "updates": "updates.jsonl"}
    if not isinstance(members, Mapping) or set(members) != set(expected_members):
        return ["v2 requires exact native member provenance"]
    for key, filename in expected_members.items():
        member = members[key]
        if (not isinstance(member, Mapping) or set(member) != {"name", "sha256"}
            or member.get("name") != f"{receipt.get('session_id')}/{filename}"
            or not isinstance(member.get("sha256"), str) or len(member["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in member["sha256"])):
            return ["v2 native member identity differs from the receipt"]
    trace = proof["native_trace"]
    if (not isinstance(trace, Mapping) or set(trace) != {"path", "sha256", "size"}
        or not isinstance(trace.get("path"), str) or not trace["path"]
        or type(trace.get("size")) is not int or trace["size"] < 1
        or not isinstance(trace.get("sha256"), str) or len(trace["sha256"]) != 64
        or any(c not in "0123456789abcdef" for c in trace["sha256"])
        or trace["sha256"] != receipt.get("trace_sha256")):
        return ["v2 native trace differs from the receipt"]
    rows = {row.get("call_id"): row for row in receipt.get("tool_receipts", []) if isinstance(row, Mapping)}
    x_calls, captures = proof["x_calls"], proof["web_captures"]
    if not isinstance(x_calls, list) or not x_calls or not isinstance(captures, list) or not captures:
        return ["v2 requires a completed native X call and bound web capture"]
    errors = []
    for call in x_calls:
        if not isinstance(call, Mapping):
            errors.append("invalid native X evidence")
            continue
        row = rows.get(call.get("call_id"), {})
        if (set(call) != {"call_id", "variant", "arguments_sha256", "result_sha256"}
            or call.get("variant") not in GROK_X_SEARCH_VARIANTS
            or row.get("tool_name") != "XSearch" or row.get("status") != "completed"
            or any(not isinstance(call.get(k), str) or len(call[k]) != 64
                   or any(c not in "0123456789abcdef" for c in call[k])
                   or row.get(k) != call[k] for k in ("arguments_sha256", "result_sha256"))):
            errors.append("native X evidence differs from the completed receipt")
    for capture in captures:
        if not isinstance(capture, Mapping):
            errors.append("invalid web capture evidence")
            continue
        row = rows.get(capture.get("tool_call_id"), {})
        if (set(capture) != {"path", "sha256", "size", "tool_call_id", "tool_result_sha256"}
            or not isinstance(capture.get("path"), str) or not capture["path"]
            or type(capture.get("size")) is not int or capture["size"] < 1
            or not isinstance(capture.get("sha256"), str) or len(capture["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in capture.get("sha256", ""))
            or capture.get("sha256") != row.get("artifact_sha256")
            or row.get("tool_name") != "WebFetch" or row.get("status") not in {"observed", "completed"}
            or not row.get("result_sha256") or row.get("result_sha256") != capture.get("tool_result_sha256")):
            errors.append("web capture differs from the completed receipt")
    return errors


def validate_capacity_benchmark_pack(pack: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a sealed, provider-specific pack without executing it."""

    required = {
        "schema_version",
        "pack_id",
        "version",
        "provider",
        "requested_model",
        "workloads",
        "config",
        "pack_sha256",
    }
    if not isinstance(pack, Mapping) or set(pack) != required:
        raise CatalogError(
            "capacity benchmark pack requires exactly: " + ", ".join(sorted(required))
        )
    try:
        normalized = json.loads(canonical_json(pack))
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"capacity benchmark pack is not JSON-safe: {exc}") from exc
    if normalized["schema_version"] != "capacity-benchmark-pack.v1":
        raise CatalogError("invalid capacity benchmark pack schema_version")
    for field in ("pack_id", "version"):
        if not isinstance(normalized[field], str) or not normalized[field].strip():
            raise CatalogError(f"capacity benchmark pack {field} is required")
    if normalized["provider"] != _CAPACITY_PROVIDER:
        raise CatalogError(f"capacity benchmark provider must be {_CAPACITY_PROVIDER}")
    if normalized["requested_model"] != _CAPACITY_REQUESTED_MODEL:
        raise CatalogError(
            f"capacity benchmark requested_model must be {_CAPACITY_REQUESTED_MODEL}"
        )
    workloads = normalized["workloads"]
    if not isinstance(workloads, list) or len(workloads) != max(_CAPACITY_LEVELS):
        raise CatalogError(
            "capacity benchmark pack requires exactly eight sealed workloads for 1→2→4→8"
        )
    workload_ids: list[str] = []
    for index, workload in enumerate(workloads):
        if not isinstance(workload, dict) or set(workload) != _CAPACITY_WORKLOAD_FIELDS:
            required_fields = ", ".join(sorted(_CAPACITY_WORKLOAD_FIELDS))
            raise CatalogError(
                f"capacity workload {index} requires exactly: {required_fields}"
            )
        workload_id = workload.get("workload_id")
        if not isinstance(workload_id, str) or not workload_id.strip():
            raise CatalogError("each capacity benchmark workload requires workload_id")
        for field, maximum in (
            ("question", 50_000),
            ("deliverable", 10_000),
            ("objective", 50_000),
        ):
            value = workload.get(field)
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > maximum
            ):
                raise CatalogError(
                    f"capacity workload {workload_id!r} {field} must be a non-empty "
                    f"string of at most {maximum} characters"
                )
        try:
            Capability(str(workload.get("capability")))
        except ValueError as exc:
            raise CatalogError(
                f"capacity workload {workload_id!r} capability is not routable"
            ) from exc
        workload_ids.append(workload_id)
    if len(workload_ids) != len(set(workload_ids)):
        raise CatalogError("capacity benchmark workload_ids must be unique")
    config = normalized["config"]
    if not isinstance(config, dict) or set(config) != _CAPACITY_CONFIG_FIELDS:
        raise CatalogError(
            "capacity benchmark config requires exactly: reasoning_effort, subagents, "
            "tool_contract"
        )
    if not isinstance(config["tool_contract"], Mapping):
        raise CatalogError("capacity benchmark tool_contract must be an exact contract object")
    capacity_tool_contract(config["tool_contract"])
    if config["reasoning_effort"] != "provider_default":
        raise CatalogError(
            "capacity benchmark reasoning_effort must be provider_default (flag omitted)"
        )
    if config["subagents"] is not False:
        raise CatalogError("capacity benchmark subagents must be false")
    expected = capacity_benchmark_pack_sha256(normalized)
    if normalized["pack_sha256"] != expected:
        raise CatalogError("capacity benchmark pack hash mismatch")
    return normalized


class Catalog:
    """Process-safe catalog used by CLI, MCP shims, and run supervisors."""

    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        self.root = (Path(root).expanduser().resolve() if root is not None else default_archive_root())
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "runs").mkdir(exist_ok=True)
        self.db_path = self.root / "catalog.sqlite"
        self._initialize()
        self._reconcile_access_ledger()

    @classmethod
    def open_existing(cls, root: str | os.PathLike[str]) -> "Catalog":
        """Open a satellite catalog without creating directories or a new sqlite."""

        path = Path(root).expanduser().resolve()
        db_path = path / "catalog.sqlite"
        if not db_path.is_file():
            raise CatalogError(f"no catalog.sqlite at {path}")
        catalog = cls.__new__(cls)
        catalog.root = path
        catalog.db_path = db_path
        catalog._initialize()
        catalog._reconcile_access_ledger()
        return catalog

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        operation = "BEGIN IMMEDIATE"
        try:
            connection.execute("BEGIN IMMEDIATE")
            operation = "transaction statement (SQL call in traceback)"
            yield connection
            operation = "COMMIT"
            connection.commit()
        except BaseException as exc:
            if isinstance(exc, sqlite3.Error):
                try:
                    databases = ", ".join(
                        f"{row[1]}={row[2]}"
                        for row in connection.execute("PRAGMA database_list")
                    )
                except sqlite3.Error:
                    databases = "unavailable"
                exc.add_note(
                    f"SQLite databases={databases}; operation={operation}; "
                    f"sqlite_errorcode={getattr(exc, 'sqlite_errorcode', None)}; "
                    f"sqlite_errorname={getattr(exc, 'sqlite_errorname', None)}"
                )
            try:
                connection.rollback()
            except sqlite3.Error as rollback_exc:
                exc.add_note(f"SQLite rollback also failed: {rollback_exc}")
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    visibility TEXT NOT NULL CHECK (visibility IN ('shared','private')),
                    state TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    continuation_of TEXT,
                    archive_uri TEXT NOT NULL UNIQUE,
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_token TEXT,
                    lease_expires_at TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    external_path TEXT,
                    external_tree_hash TEXT,
                    external_file_count INTEGER,
                    external_total_bytes INTEGER,
                    seal_sha256 TEXT,
                    seal_engine_json TEXT
                );
                CREATE INDEX IF NOT EXISTS runs_owner_created ON runs(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS mutations (
                    owner_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('PENDING','COMPLETE','FAILED')),
                    token TEXT,
                    result_json TEXT,
                    error_text TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, operation, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    delivery_token TEXT
                );
                CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(delivered_at, outbox_id);
                CREATE TABLE IF NOT EXISTS evidence (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    evidence_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    source_uri TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, evidence_id)
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    artifact_id TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, artifact_id),
                    UNIQUE(run_id, relative_path)
                );
                CREATE TABLE IF NOT EXISTS inputs (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    input_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, input_id)
                );
                CREATE TABLE IF NOT EXISTS pending_input_requests (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    request_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('OPEN','BOUND','CONSUMED')),
                    payload_json TEXT NOT NULL,
                    bound_input_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, request_id),
                    UNIQUE(run_id, bound_input_id)
                );
                CREATE TABLE IF NOT EXISTS input_bindings (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    input_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('BOUND','CONSUMED')),
                    payload_json TEXT NOT NULL,
                    supplied_at TEXT NOT NULL,
                    consumed_at TEXT,
                    consumed_by_attempt_id TEXT,
                    PRIMARY KEY(run_id, input_id),
                    UNIQUE(run_id, request_id),
                    FOREIGN KEY(run_id, request_id)
                        REFERENCES pending_input_requests(run_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS branches (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    branch_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, branch_id),
                    UNIQUE(run_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    run_id TEXT NOT NULL REFERENCES runs(run_id),
                    attempt_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, attempt_id),
                    UNIQUE(run_id, idempotency_key),
                    FOREIGN KEY(run_id, branch_id) REFERENCES branches(run_id, branch_id)
                );
                CREATE TABLE IF NOT EXISTS access_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    previous_event_hash TEXT,
                    payload_json TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS campaign_policies (
                    owner_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    policy_digest TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (owner_id, client_id, campaign_id)
                );
                CREATE TABLE IF NOT EXISTS campaign_cells (
                    owner_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    cell_slot TEXT NOT NULL,
                    run_id TEXT,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (owner_id, client_id, campaign_id, cell_slot)
                );
                CREATE TABLE IF NOT EXISTS campaign_capacity (
                    capacity_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    cell_slot TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    run_id TEXT,
                    attempt_id TEXT,
                    session_id TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS campaign_session_identity
                    ON campaign_capacity(
                        owner_id, client_id, campaign_id, session_id
                    )
                    WHERE kind = 'session'
                      AND session_id IS NOT NULL
                      AND status != 'released';
                """
            )
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5("
                "run_id UNINDEXED, evidence_id UNINDEXED, text, source_uri UNINDEXED)"
            )
            self._add_missing_columns(connection)

    @staticmethod
    def _add_missing_columns(connection: sqlite3.Connection) -> None:
        """Additive schema evolution for catalogs created by an older engine.

        ``CREATE TABLE IF NOT EXISTS`` leaves an existing table untouched, so a
        column added to the statement above never reaches a database already on
        disk. Adding it here is additive and nullable: existing rows keep their
        values and read back as legacy, never as a mismatch.
        """

        present = {row["name"] for row in connection.execute("PRAGMA table_info(runs)")}
        for name in ("seal_sha256", "seal_engine_json"):
            if name not in present:
                connection.execute(f"ALTER TABLE runs ADD COLUMN {name} TEXT")
        capacity_cols = {
            row["name"] for row in connection.execute("PRAGMA table_info(campaign_capacity)")
        }
        if capacity_cols and "cell_slot" not in capacity_cols:
            connection.execute("ALTER TABLE campaign_capacity ADD COLUMN cell_slot TEXT")

    @staticmethod
    def _assert_campaign_wall(started_at: str, wall: int, campaign_id: str) -> None:
        from datetime import datetime as dt

        from .campaign_policy import CAMPAIGN_WALL_EXCEEDED, CampaignReservationError

        try:
            origin = dt.fromisoformat(str(started_at).replace("Z", "+00:00"))
            now = dt.fromisoformat(utc_now().replace("Z", "+00:00"))
        except Exception as exc:
            raise CampaignReservationError(
                CAMPAIGN_WALL_EXCEEDED,
                f"campaign {campaign_id} wall clock cannot be read",
            ) from exc
        if (now - origin).total_seconds() > wall:
            raise CampaignReservationError(
                CAMPAIGN_WALL_EXCEEDED,
                f"campaign {campaign_id} exceeded max_wall_s={wall}",
            )

    @staticmethod
    def _campaign_snapshot_from_connection(
        connection: sqlite3.Connection,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
        cell_slot: str,
        digest: str,
        policy: Mapping[str, Any],
    ) -> dict[str, Any]:
        def _sum(kind: str, statuses: tuple[str, ...]) -> int:
            placeholders = ",".join("?" * len(statuses))
            return int(
                connection.execute(
                    "SELECT COALESCE(SUM(units),0) FROM campaign_capacity "
                    "WHERE owner_id=? AND client_id=? AND campaign_id=? "
                    f"AND kind=? AND status IN ({placeholders})",
                    (owner_id, client_id, campaign_id, kind, *statuses),
                ).fetchone()[0]
            )

        token_cap = policy.get("max_total_tokens")
        reserved_runs = _sum("run", ("reserved", "consumed"))
        reserved_sessions = _sum("session", ("reserved", "consumed"))
        reserved_tokens = _sum("tokens", ("reserved", "consumed"))
        consumed_tokens = _sum("tokens", ("consumed",))
        return {
            "campaign_id": campaign_id,
            "cell_slot": cell_slot,
            "policy_digest": digest,
            "policy": dict(policy),
            "authorized": {
                "runs": int(policy["max_runs"]),
                "sessions": int(policy["max_physical_sessions"]),
                "tokens": token_cap,
            },
            "reserved": {
                "runs": reserved_runs,
                "sessions": reserved_sessions,
                "tokens": reserved_tokens,
            },
            "consumed": {"tokens": consumed_tokens},
            "remaining": {
                "runs": int(policy["max_runs"]) - reserved_runs,
                "sessions": int(policy["max_physical_sessions"]) - reserved_sessions,
                "tokens": (
                    None if token_cap is None else int(token_cap) - reserved_tokens
                ),
            },
        }

    def reserve_campaign_start(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign: Mapping[str, Any],
        member_count: int,
        estimated_tokens: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Atomically seal policy, take a unique cell, and reserve run+token units."""

        from .campaign_policy import (
            CAMPAIGN_CELL_SLOT_USED,
            CAMPAIGN_MEMBER_CAP_EXCEEDED,
            CAMPAIGN_POLICY_MISMATCH,
            CAMPAIGN_RUN_CAP_EXHAUSTED,
            CAMPAIGN_TOKEN_CEILING_EXCEEDED,
            CAMPAIGN_WALL_EXCEEDED,
            CampaignReservationError,
        )

        campaign_id = str(campaign["id"])
        cell_slot = str(campaign["cell_slot"])
        digest = str(campaign["policy_digest"])
        now = utc_now()
        with self._transaction() as connection:
            stored = connection.execute(
                "SELECT policy_digest, policy_json, created_at FROM campaign_policies "
                "WHERE owner_id=? AND client_id=? AND campaign_id=?",
                (owner_id, client_id, campaign_id),
            ).fetchone()
            policy = campaign.get("policy")
            if stored is None:
                if not isinstance(policy, Mapping):
                    raise CampaignReservationError(
                        CAMPAIGN_POLICY_MISMATCH,
                        "the first request for a campaign must include campaign.policy",
                    )
                connection.execute(
                    "INSERT INTO campaign_policies("
                    "owner_id, client_id, campaign_id, policy_digest, policy_json, created_at"
                    ") VALUES(?,?,?,?,?,?)",
                    (
                        owner_id,
                        client_id,
                        campaign_id,
                        digest,
                        json.dumps(dict(policy), sort_keys=True),
                        now,
                    ),
                )
                sealed_policy = dict(policy)
                started_at = now
            else:
                if stored["policy_digest"] != digest:
                    raise CampaignReservationError(
                        CAMPAIGN_POLICY_MISMATCH,
                        "campaign.policy_digest does not match the sealed campaign policy",
                    )
                sealed_policy = json.loads(stored["policy_json"])
                started_at = stored["created_at"]
            if member_count > int(sealed_policy["max_members_per_run"]):
                raise CampaignReservationError(
                    CAMPAIGN_MEMBER_CAP_EXCEEDED,
                    f"roster has {member_count} members; policy max_members_per_run is "
                    f"{sealed_policy['max_members_per_run']}",
                )
            wall = int(sealed_policy["max_wall_s"])
            if wall == 0:
                raise CampaignReservationError(
                    CAMPAIGN_WALL_EXCEEDED,
                    f"campaign {campaign_id} max_wall_s=0 is immediate exhaustion, not unlimited",
                )
            if wall > 0:
                self._assert_campaign_wall(started_at, wall, campaign_id)
            existing_cell = connection.execute(
                "SELECT idempotency_key, run_id FROM campaign_cells "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=?",
                (owner_id, client_id, campaign_id, cell_slot),
            ).fetchone()
            if existing_cell is not None:
                if str(existing_cell["idempotency_key"]) != idempotency_key:
                    raise CampaignReservationError(
                        CAMPAIGN_CELL_SLOT_USED,
                        f"campaign {campaign_id} cell_slot {cell_slot!r} is already used",
                    )
                return self._campaign_snapshot_from_connection(
                    connection,
                    owner_id=owner_id,
                    client_id=client_id,
                    campaign_id=campaign_id,
                    cell_slot=cell_slot,
                    digest=digest,
                    policy=sealed_policy,
                )
            try:
                connection.execute(
                    "INSERT INTO campaign_cells("
                    "owner_id, client_id, campaign_id, cell_slot, run_id, "
                    "idempotency_key, created_at"
                    ") VALUES(?,?,?,?,NULL,?,?)",
                    (
                        owner_id,
                        client_id,
                        campaign_id,
                        cell_slot,
                        idempotency_key,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise CampaignReservationError(
                    CAMPAIGN_CELL_SLOT_USED,
                    f"campaign {campaign_id} cell_slot {cell_slot!r} is already used",
                ) from exc
            run_count = connection.execute(
                "SELECT COUNT(*) FROM campaign_capacity "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? "
                "AND kind='run' AND status!='released'",
                (owner_id, client_id, campaign_id),
            ).fetchone()[0]
            if run_count >= int(sealed_policy["max_runs"]):
                raise CampaignReservationError(
                    CAMPAIGN_RUN_CAP_EXHAUSTED,
                    f"campaign {campaign_id} already reserved {run_count} runs "
                    f"(max_runs={sealed_policy['max_runs']})",
                )
            token_cap = sealed_policy.get("max_total_tokens")
            token_used = connection.execute(
                "SELECT COALESCE(SUM(units),0) FROM campaign_capacity "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? "
                "AND kind='tokens' AND status IN ('reserved','consumed')",
                (owner_id, client_id, campaign_id),
            ).fetchone()[0]
            if (
                token_cap is not None
                and int(token_used) + int(estimated_tokens) > int(token_cap)
            ):
                remaining = max(0, int(token_cap) - int(token_used))
                raise CampaignReservationError(
                    CAMPAIGN_TOKEN_CEILING_EXCEEDED,
                    f"{cell_slot} estimate {estimated_tokens} exceeds remaining "
                    f"campaign tokens {remaining}",
                )
            connection.execute(
                "INSERT INTO campaign_capacity("
                "owner_id, client_id, campaign_id, cell_slot, kind, units, run_id, "
                "attempt_id, session_id, status, created_at"
                ") VALUES(?,?,?,?,'run',1,NULL,NULL,NULL,'reserved',?)",
                (owner_id, client_id, campaign_id, cell_slot, now),
            )
            if token_cap is not None:
                connection.execute(
                    "INSERT INTO campaign_capacity("
                    "owner_id, client_id, campaign_id, cell_slot, kind, units, run_id, "
                    "attempt_id, session_id, status, created_at"
                    ") VALUES(?,?,?,?,'tokens',?,NULL,NULL,NULL,'reserved',?)",
                    (
                        owner_id,
                        client_id,
                        campaign_id,
                        cell_slot,
                        int(estimated_tokens),
                        now,
                    ),
                )
            remaining_runs = int(sealed_policy["max_runs"]) - (run_count + 1)
            remaining_tokens = (
                None
                if token_cap is None
                else int(token_cap) - int(token_used) - int(estimated_tokens)
            )
            return {
                "campaign_id": campaign_id,
                "cell_slot": cell_slot,
                "policy_digest": digest,
                "policy": sealed_policy,
                "authorized": {
                    "runs": int(sealed_policy["max_runs"]),
                    "sessions": int(sealed_policy["max_physical_sessions"]),
                    "tokens": token_cap,
                },
                "reserved": {
                    "runs": run_count + 1,
                    "tokens": int(token_used) + int(estimated_tokens),
                },
                "consumed": {"runs": 0, "tokens": int(token_used)},
                "remaining": {
                    "runs": remaining_runs,
                    "tokens": remaining_tokens,
                },
            }

    def bind_campaign_cell_run(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
        cell_slot: str,
        run_id: str,
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE campaign_cells SET run_id=? "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=?",
                (run_id, owner_id, client_id, campaign_id, cell_slot),
            )
            connection.execute(
                "UPDATE campaign_capacity SET run_id=? "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=? "
                "AND run_id IS NULL AND status='reserved'",
                (run_id, owner_id, client_id, campaign_id, cell_slot),
            )

    def release_campaign_start(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
        cell_slot: str,
    ) -> None:
        with self._transaction() as connection:
            connection.execute(
                "DELETE FROM campaign_cells WHERE owner_id=? AND client_id=? "
                "AND campaign_id=? AND cell_slot=? AND run_id IS NULL",
                (owner_id, client_id, campaign_id, cell_slot),
            )
            connection.execute(
                "UPDATE campaign_capacity SET status='released' "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=? "
                "AND run_id IS NULL AND status='reserved'",
                (owner_id, client_id, campaign_id, cell_slot),
            )

    def reserve_campaign_session(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
        session_id: str,
        attempt_id: str,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        from .campaign_policy import (
            CAMPAIGN_SESSION_CAP_EXHAUSTED,
            CAMPAIGN_WALL_EXCEEDED,
            CampaignReservationError,
        )

        now = utc_now()
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT capacity_id, status FROM campaign_capacity "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? "
                "AND kind='session' AND session_id=? AND status!='released'",
                (owner_id, client_id, campaign_id, session_id),
            ).fetchone()
            if existing is not None:
                return {"status": "replay", "session_id": session_id}
            policy_row = connection.execute(
                "SELECT policy_json FROM campaign_policies "
                "WHERE owner_id=? AND client_id=? AND campaign_id=?",
                (owner_id, client_id, campaign_id),
            ).fetchone()
            if policy_row is None:
                raise CampaignReservationError(
                    CAMPAIGN_SESSION_CAP_EXHAUSTED,
                    f"campaign {campaign_id} has no sealed policy",
                )
            policy = json.loads(policy_row["policy_json"])
            wall = int(policy["max_wall_s"])
            if wall == 0:
                raise CampaignReservationError(
                    CAMPAIGN_WALL_EXCEEDED,
                    f"campaign {campaign_id} max_wall_s=0 is immediate exhaustion, not unlimited",
                )
            started = connection.execute(
                "SELECT created_at FROM campaign_policies "
                "WHERE owner_id=? AND client_id=? AND campaign_id=?",
                (owner_id, client_id, campaign_id),
            ).fetchone()
            if wall > 0 and started is not None:
                self._assert_campaign_wall(started["created_at"], wall, campaign_id)
            used = connection.execute(
                "SELECT COUNT(*) FROM campaign_capacity "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? "
                "AND kind='session' AND status!='released'",
                (owner_id, client_id, campaign_id),
            ).fetchone()[0]
            maximum = int(policy["max_physical_sessions"])
            if used >= maximum:
                raise CampaignReservationError(
                    CAMPAIGN_SESSION_CAP_EXHAUSTED,
                    f"campaign {campaign_id} session cap {maximum} exhausted",
                )
            cell_slot = ""
            if run_id:
                cell_row = connection.execute(
                    "SELECT cell_slot FROM campaign_cells "
                    "WHERE owner_id=? AND client_id=? AND campaign_id=? AND run_id=?",
                    (owner_id, client_id, campaign_id, run_id),
                ).fetchone()
                if cell_row is not None:
                    cell_slot = str(cell_row["cell_slot"])
            if not cell_slot:
                raise CampaignReservationError(
                    CAMPAIGN_SESSION_CAP_EXHAUSTED,
                    f"campaign {campaign_id} session has no bound cell_slot",
                )
            connection.execute(
                "INSERT INTO campaign_capacity("
                "owner_id, client_id, campaign_id, cell_slot, kind, units, run_id, "
                "attempt_id, session_id, status, created_at"
                ") VALUES(?,?,?,?,'session',1,?,?,?,'reserved',?)",
                (
                    owner_id,
                    client_id,
                    campaign_id,
                    cell_slot,
                    run_id,
                    attempt_id,
                    session_id,
                    now,
                ),
            )
            return {
                "status": "reserved",
                "session_id": session_id,
                "remaining": maximum - used - 1,
            }

    def settle_campaign_run(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
        cell_slot: str,
        run_id: str,
        actual_tokens: int | None,
        usage_missing: bool,
    ) -> None:
        """Replace this cell's token reservation with observed usage.

        Missing usage does not become 0: the reservation stays until a number
        is observed. Overshoot is stored as consumed units.
        """

        if usage_missing or actual_tokens is None:
            return
        with self._transaction() as connection:
            connection.execute(
                "UPDATE campaign_capacity SET units=?, status='consumed', run_id=? "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=? "
                "AND kind='tokens' AND status!='released'",
                (
                    int(actual_tokens),
                    run_id,
                    owner_id,
                    client_id,
                    campaign_id,
                    cell_slot,
                ),
            )
            connection.execute(
                "UPDATE campaign_capacity SET status='consumed', run_id=? "
                "WHERE owner_id=? AND client_id=? AND campaign_id=? AND cell_slot=? "
                "AND kind='run' AND status='reserved'",
                (run_id, owner_id, client_id, campaign_id, cell_slot),
            )

    def campaign_capacity_snapshot(
        self,
        *,
        owner_id: str,
        client_id: str,
        campaign_id: str,
    ) -> dict[str, Any]:
        with self._connection() as connection:
            policy_row = connection.execute(
                "SELECT policy_json, policy_digest FROM campaign_policies "
                "WHERE owner_id=? AND client_id=? AND campaign_id=?",
                (owner_id, client_id, campaign_id),
            ).fetchone()
            if policy_row is None:
                return {}
            policy = json.loads(policy_row["policy_json"])
            def _sum(kind: str, statuses: tuple[str, ...]) -> int:
                placeholders = ",".join("?" * len(statuses))
                return int(
                    connection.execute(
                        f"SELECT COALESCE(SUM(units),0) FROM campaign_capacity "
                        f"WHERE owner_id=? AND client_id=? AND campaign_id=? "
                        f"AND kind=? AND status IN ({placeholders})",
                        (owner_id, client_id, campaign_id, kind, *statuses),
                    ).fetchone()[0]
                )
            reserved_runs = _sum("run", ("reserved", "consumed"))
            reserved_sessions = _sum("session", ("reserved", "consumed"))
            reserved_tokens = _sum("tokens", ("reserved", "consumed"))
            consumed_tokens = _sum("tokens", ("consumed",))
            token_cap = policy.get("max_total_tokens")
            return {
                "policy_digest": policy_row["policy_digest"],
                "policy": policy,
                "authorized": {
                    "runs": int(policy["max_runs"]),
                    "sessions": int(policy["max_physical_sessions"]),
                    "tokens": token_cap,
                },
                "reserved": {
                    "runs": reserved_runs,
                    "sessions": reserved_sessions,
                    "tokens": reserved_tokens,
                },
                "consumed": {"tokens": consumed_tokens},
                "remaining": {
                    "runs": int(policy["max_runs"]) - reserved_runs,
                    "sessions": int(policy["max_physical_sessions"]) - reserved_sessions,
                    "tokens": (
                        None
                        if token_cap is None
                        else int(token_cap) - reserved_tokens
                    ),
                },
            }

    def close(self) -> None:
        """Compatibility hook; connections are already scoped per operation."""

    def __enter__(self) -> "Catalog":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def archive(self, run_id: str) -> RunArchive:
        return RunArchive(self.root, run_id)

    @staticmethod
    def _record(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            owner_id=row["owner_id"],
            client_id=row["client_id"],
            visibility=Visibility(row["visibility"]),
            state=RunState(row["state"]),
            request=_decode(row["request_json"]),
            continuation_of=row["continuation_of"],
            archive_uri=row["archive_uri"],
            result=_decode(row["result_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            fencing_token=row["fencing_token"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            cancel_requested=bool(row["cancel_requested"]),
            external_path=row["external_path"],
            external_tree_hash=row["external_tree_hash"],
            seal_sha256=row["seal_sha256"],
            seal_engine=_decode(row["seal_engine_json"]),
        )

    @staticmethod
    def _authorize(row: sqlite3.Row, owner_id: str | None, client_id: str | None = None) -> None:
        if owner_id is None:
            return
        if row["owner_id"] != owner_id:
            raise AccessDeniedError(f"run {row['run_id']} belongs to another owner")
        if row["visibility"] == Visibility.PRIVATE.value and row["client_id"] != client_id:
            raise AccessDeniedError(f"run {row['run_id']} is private to its originating client")

    def _row(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        owner_id: str | None,
        client_id: str | None = None,
    ) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise RunNotFoundError(run_id)
        self._authorize(row, owner_id, client_id)
        return row

    def get_run(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> RunRecord:
        with self._connection() as connection:
            return self._record(self._row(connection, run_id, owner_id, client_id))

    def list_runs(
        self,
        owner_id: str | None = None,
        visibility: str | Visibility | None = None,
        limit: int = 100,
        client_id: str | None = None,
    ) -> list[RunRecord]:
        if owner_id is not None and client_id is None:
            raise CatalogError("client_id is required for owner-scoped run listing")
        if limit < 1 or limit > 1000:
            raise CatalogError("limit must be between 1 and 1000")
        clauses: list[str] = []
        params: list[Any] = []
        if owner_id is not None:
            clauses.append("owner_id=?")
            params.append(owner_id)
            clauses.append("(visibility='shared' OR client_id=?)")
            params.append(client_id)
        if visibility is not None:
            clauses.append("visibility=?")
            params.append(Visibility(str(visibility)).value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM runs{where} ORDER BY created_at DESC LIMIT ?", (*params, limit)
            ).fetchall()
        return [self._record(row) for row in rows]

    def list_visible_runs(
        self,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> list[RunRecord]:
        """Every run the caller may see. The usage ledger has no page size."""

        if owner_id is not None and client_id is None:
            raise CatalogError("client_id is required for owner-scoped run listing")
        clauses: list[str] = []
        params: list[Any] = []
        if owner_id is not None:
            clauses.append("owner_id=?")
            params.append(owner_id)
            clauses.append("(visibility='shared' OR client_id=?)")
            params.append(client_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM runs{where} ORDER BY created_at DESC",
                tuple(params),
            ).fetchall()
        return [self._record(row) for row in rows]

    def reserve_mutation(
        self, owner_id: str, operation: str, key: str, payload: Mapping[str, Any]
    ) -> MutationReservation:
        if not owner_id or not operation or not key:
            raise CatalogError("owner_id, operation, and idempotency key are required")
        payload_hash = sha256_bytes(canonical_json(payload))
        now = utc_now()
        token = secrets.token_urlsafe(24)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM mutations WHERE owner_id=? AND operation=? AND idempotency_key=?",
                (owner_id, operation, key),
            ).fetchone()
            if row is not None:
                if row["payload_hash"] != payload_hash:
                    raise IdempotencyConflict(
                        "the idempotency key was already used with a different payload"
                    )
                return MutationReservation(
                    owner_id,
                    operation,
                    key,
                    payload_hash,
                    True,
                    row["status"],
                    None,
                    _decode(row["result_json"]),
                    row["error_text"],
                )
            connection.execute(
                "INSERT INTO mutations VALUES(?,?,?,?,? ,?,?,?, ?,?)",
                (owner_id, operation, key, payload_hash, "PENDING", token, None, None, now, now),
            )
        return MutationReservation(
            owner_id, operation, key, payload_hash, False, "PENDING", token, None, None
        )

    def get_mutation(
        self, owner_id: str, operation: str, key: str
    ) -> MutationReservation | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM mutations WHERE owner_id=? AND operation=? AND idempotency_key=?",
                (owner_id, operation, key),
            ).fetchone()
        if row is None:
            return None
        return MutationReservation(
            owner_id,
            operation,
            key,
            row["payload_hash"],
            True,
            row["status"],
            None,
            _decode(row["result_json"]),
            row["error_text"],
        )

    def wait_mutation(
        self,
        owner_id: str,
        operation: str,
        key: str,
        timeout_seconds: float = 5.0,
        poll_seconds: float = 0.02,
    ) -> MutationReservation:
        deadline = time.monotonic() + timeout_seconds
        while True:
            reservation = self.get_mutation(owner_id, operation, key)
            if reservation is None:
                raise CatalogError("mutation reservation disappeared")
            if reservation.status != "PENDING" or time.monotonic() >= deadline:
                return reservation
            time.sleep(poll_seconds)

    def complete_mutation(self, reservation: MutationReservation, result: Any) -> None:
        if reservation.is_replay or reservation.token is None:
            raise CatalogError("only the owner of a new mutation reservation may complete it")
        with self._transaction() as connection:
            changed = connection.execute(
                "UPDATE mutations SET status='COMPLETE',result_json=?,token=NULL,updated_at=? "
                "WHERE owner_id=? AND operation=? AND idempotency_key=? AND token=? AND status='PENDING'",
                (
                    _json(result),
                    utc_now(),
                    reservation.owner_id,
                    reservation.operation,
                    reservation.key,
                    reservation.token,
                ),
            ).rowcount
            if changed != 1:
                raise CatalogError("mutation reservation is no longer owned")

    def fail_mutation(self, reservation: MutationReservation, error: str) -> None:
        if reservation.is_replay or reservation.token is None:
            return
        with self._transaction() as connection:
            connection.execute(
                "UPDATE mutations SET status='FAILED',error_text=?,token=NULL,updated_at=? "
                "WHERE owner_id=? AND operation=? AND idempotency_key=? AND token=?",
                (
                    error[:4000],
                    utc_now(),
                    reservation.owner_id,
                    reservation.operation,
                    reservation.key,
                    reservation.token,
                ),
            )

    def create_run(
        self,
        request: Mapping[str, Any],
        owner_id: str,
        client_id: str,
        continuation_of: str | None = None,
        run_id: str | None = None,
        roster: Mapping[str, Any] | None = None,
        local_source_bundle: FrozenLocalSourceBundle | None = None,
        provider_configuration: Mapping[str, Any] | None = None,
    ) -> RunRecord:
        normalized = validate_research_request(request)
        from .search_plan import resolve_search_plan
        search_plan = resolve_search_plan(normalized.to_dict(), roster)
        expected_local_paths = tuple(normalized.local_sources)
        actual_local_paths = tuple(
            item.request_path for item in (local_source_bundle.sources if local_source_bundle else ())
        )
        if actual_local_paths != expected_local_paths:
            raise CatalogError("local source bundle does not match request.local_sources")
        if not owner_id or not client_id:
            raise CatalogError("owner_id and client_id are required")
        run_id = run_id or _ulid()
        if continuation_of is not None:
            self.get_run(continuation_of, owner_id, client_id)
        archive = self.archive(run_id)
        manifest: dict[str, Any] = {
            "owner_id": owner_id,
            "client_id": client_id,
            "visibility_at_creation": normalized.visibility.value,
            "continuation_of": continuation_of,
        }
        if roster is not None:
            manifest["selection_mode"] = str(roster.get("selection_mode", "CLIENT_SELECTED"))
            manifest["roster_sha256"] = str(roster["roster_sha256"])
        else:
            manifest["selection_mode"] = "LEGACY_DYNAMIC"
        if local_source_bundle is not None:
            manifest["local_source_count"] = len(local_source_bundle.sources)
            manifest["local_source_set_sha256"] = local_source_bundle.source_set_sha256
        if provider_configuration is not None:
            manifest["provider_configuration_sha256"] = sha256_bytes(canonical_json(provider_configuration))
        archive.create(normalized, manifest)
        archive.write_atomic("runtime/search-plan.v1.json", search_plan)
        if provider_configuration is not None:
            archive.write_once("provider-configuration.v1.json", canonical_json(provider_configuration))
        write_engine_identity(archive, capture_engine_identity())
        write_local_source_bundle(archive, local_source_bundle)
        if roster is not None:
            archive.write_atomic("roster.v1.json", dict(roster))
        now = utc_now()
        try:
            with self._transaction() as connection:
                connection.execute(
                    "INSERT INTO runs(run_id,owner_id,client_id,visibility,state,request_json,"
                    "continuation_of,archive_uri,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        owner_id,
                        client_id,
                        normalized.visibility.value,
                        RunState.QUEUED.value,
                        _json(normalized.to_dict()),
                        continuation_of,
                        archive.uri,
                        now,
                        now,
                    ),
                )
                self._outbox(connection, run_id, "RUN_CREATED", {"run_id": run_id})
        except Exception:
            # The archive remains as recoverable evidence rather than being deleted.
            raise
        return self.get_run(run_id)

    def load_roster(self, run_id: str) -> dict[str, Any] | None:
        path = self.archive(run_id).path / "roster.v1.json"
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CatalogError(f"roster.v1.json is unreadable for {run_id}: {exc}") from exc
        if not isinstance(payload, dict):
            raise CatalogError(f"roster.v1.json is invalid for {run_id}")
        return payload

    def start_run(
        self,
        request: Mapping[str, Any],
        owner_id: str,
        client_id: str,
        idempotency_key: str,
        continuation_of: str | None = None,
        operation: str = "start_research",
        roster: Mapping[str, Any] | None = None,
        local_source_loader: Callable[[], FrozenLocalSourceBundle | None] | None = None,
        provider_configuration: Mapping[str, Any] | None = None,
    ) -> RunRecord:
        replay = self.legacy_start_replay(request, owner_id, client_id, idempotency_key,
                                          roster=roster, operation=operation,
                                          continuation_of=continuation_of,
                                          provider_configuration=provider_configuration)
        if replay is not None:
            return replay
        normalized = validate_research_request(request)
        if bool(normalized.local_sources) != bool(local_source_loader):
            raise CatalogError(
                "request.local_sources must be frozen by the host during run creation"
            )
        if not owner_id or not client_id or not idempotency_key:
            raise CatalogError("owner_id, client_id, and idempotency_key are required")
        if operation not in {"start_research", "continue_research"}:
            raise CatalogError("run creation operation must be start_research or continue_research")
        if operation == "continue_research" and not continuation_of:
            raise CatalogError("continue_research requires continuation_of")
        if operation == "start_research" and continuation_of is not None:
            raise CatalogError("start_research cannot set continuation_of; use continue_run")
        if continuation_of is not None:
            # Authorization happens before the owner-scoped key is reserved so a
            # foreign client cannot poison a legitimate private continuation.
            self.get_run(continuation_of, owner_id, client_id)
        payload = {
            "request": normalized.to_dict(),
            "continuation_of": continuation_of,
            "roster_sha256": None if roster is None else str(roster["roster_sha256"]),
        }
        if provider_configuration is not None:
            payload["provider_configuration"] = dict(provider_configuration)
        payload_hash = sha256_bytes(canonical_json(payload))
        now = utc_now()
        with self._transaction() as connection:
            mutation = connection.execute(
                "SELECT * FROM mutations WHERE owner_id=? AND operation=? AND idempotency_key=?",
                (owner_id, operation, idempotency_key),
            ).fetchone()
            if mutation is None:
                run_id = _ulid()
                reserved_result = {"run_id": run_id, "origin_client_id": client_id}
                connection.execute(
                    "INSERT INTO mutations VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        owner_id,
                        operation,
                        idempotency_key,
                        payload_hash,
                        "PENDING",
                        None,
                        _json(reserved_result),
                        None,
                        now,
                        now,
                    ),
                )
                origin_client_id = client_id
            else:
                if mutation["payload_hash"] != payload_hash:
                    raise IdempotencyConflict(
                        "the idempotency key was already used with a different payload"
                    )
                reserved_result = _decode(mutation["result_json"])
                if not isinstance(reserved_result, Mapping) or "run_id" not in reserved_result:
                    # Repair reservations written by an interrupted older runtime.
                    reserved_result = {"run_id": _ulid(), "origin_client_id": client_id}
                    connection.execute(
                        "UPDATE mutations SET result_json=?,updated_at=? WHERE owner_id=? AND operation=? AND idempotency_key=?",
                        (_json(reserved_result), now, owner_id, operation, idempotency_key),
                    )
                run_id = str(reserved_result["run_id"])
                origin_client_id = str(reserved_result.get("origin_client_id") or client_id)
                if mutation["status"] == "FAILED":
                    raise CatalogError(
                        f"idempotent {operation} previously failed: "
                        + (mutation["error_text"] or "unknown failure")
                    )

        try:
            existing = self.get_run(run_id)
        except RunNotFoundError:
            existing = None
        if existing is None:
            creation_lock = self.root / f".create-{run_id}.lock"
            with _ExclusiveFileLock(creation_lock):
                try:
                    existing = self.get_run(run_id)
                except RunNotFoundError:
                    existing = None
                if existing is None:
                    if self.archive(run_id).path.exists():
                        existing = self._adopt_orphaned_archive(
                            run_id,
                            normalized.to_dict(),
                            owner_id,
                            origin_client_id,
                            continuation_of,
                            expected_local_sources=normalized.local_sources,
                        )
                    else:
                        local_source_bundle = (
                            local_source_loader() if local_source_loader is not None else None
                        )
                        existing = self.create_run(
                            normalized.to_dict(),
                            owner_id,
                            origin_client_id,
                            continuation_of,
                            run_id,
                            roster=roster,
                            local_source_bundle=local_source_bundle,
                            provider_configuration=provider_configuration,
                        )
        if provider_configuration is not None:
            bound = self.archive(run_id).path / "provider-configuration.v1.json"
            if not bound.is_file() or bound.read_bytes() != canonical_json(provider_configuration):
                raise CatalogError("operator provider configuration differs from the original run")
        with self._transaction() as connection:
            connection.execute(
                "UPDATE mutations SET status='COMPLETE',token=NULL,error_text=NULL,updated_at=? "
                "WHERE owner_id=? AND operation=? AND idempotency_key=? AND payload_hash=?",
                (utc_now(), owner_id, operation, idempotency_key, payload_hash),
            )
        try:
            return self.get_run(run_id, owner_id, client_id)
        except AccessDeniedError:
            # A private run stays bound to the client that won the first durable
            # reservation even when another client replays the same key.
            raise

    def legacy_start_replay(
        self, request: Mapping[str, Any], owner_id: str, client_id: str,
        idempotency_key: str, *, roster: Mapping[str, Any] | None = None,
        operation: str = "start_research", continuation_of: str | None = None,
        provider_configuration: Mapping[str, Any] | None = None,
    ) -> RunRecord | None:
        """Match an old mutation without upgrading its request or its hash.

        The candidate is normalized with today's non-plan defaults, then checked
        against the original mutation digest with its original schema. No old
        archive/catalog bytes are rewritten. Explicit plans cannot replay it.
        """
        reservation = self.get_mutation(owner_id, operation, idempotency_key)
        if reservation is None or not isinstance(reservation.result, Mapping):
            return None
        run_id = reservation.result.get("run_id")
        if not run_id:
            return None
        try:
            record = self.get_run(str(run_id), owner_id, client_id)
        except RunNotFoundError:
            return None
        old = record.request
        if "search_plan" in old or old.get("schema_version") == "research-request.v1.3":
            return None
        if reservation.status != "COMPLETE":
            raise CatalogError("legacy run creation is unfinished; reconcile the original reservation before upgrading")
        if "search_plan" in request or request.get("schema_version") == "research-request.v1.3":
            raise IdempotencyConflict("the legacy idempotency key cannot change its search plan")
        candidate = validate_research_request(request).to_dict()
        candidate.pop("search_plan", None)
        candidate["schema_version"] = old.get("schema_version", "research-request.v1.1")
        payload = {"request": candidate,
            "continuation_of": continuation_of,
            "roster_sha256": None if roster is None else str(roster["roster_sha256"])}
        if provider_configuration is not None:
            payload["provider_configuration"] = dict(provider_configuration)
        digest = sha256_bytes(canonical_json(payload))
        if digest != reservation.payload_hash:
            raise IdempotencyConflict("the idempotency key was already used with a different payload")
        return record

    def continue_run(
        self,
        request: Mapping[str, Any],
        owner_id: str,
        client_id: str,
        idempotency_key: str,
        continuation_of: str,
        roster: Mapping[str, Any] | None = None,
        local_source_loader: Callable[[], FrozenLocalSourceBundle | None] | None = None,
        provider_configuration: Mapping[str, Any] | None = None,
    ) -> RunRecord:
        return self.start_run(
            request,
            owner_id,
            client_id,
            idempotency_key,
            continuation_of=continuation_of,
            operation="continue_research",
            roster=roster,
            local_source_loader=local_source_loader,
            provider_configuration=provider_configuration,
        )

    def _adopt_orphaned_archive(
        self,
        run_id: str,
        expected_request: Mapping[str, Any],
        owner_id: str,
        client_id: str,
        continuation_of: str | None,
        expected_local_sources: Sequence[str] = (),
    ) -> RunRecord:
        archive = self.archive(run_id)
        request_path = archive.path / "request.v1.json"
        manifest_path = archive.path / "manifest.v1.json"
        if not request_path.is_file() or not manifest_path.is_file():
            raise CatalogError(f"allocated run {run_id} has an incomplete orphaned archive")
        archived_request = json.loads(request_path.read_text(encoding="utf-8"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if canonical_json(archived_request) != canonical_json(expected_request):
            raise IdempotencyConflict("orphaned archive request does not match its reservation")
        local_bundle = load_local_source_bundle(archive.path)
        archived_local_sources = tuple(
            str(item.get("request_path"))
            for item in (local_bundle.get("sources", []) if local_bundle else [])
        )
        if archived_local_sources != tuple(expected_local_sources):
            raise IdempotencyConflict(
                "orphaned archive local source package does not match its reservation"
            )
        if manifest.get("owner_id") != owner_id or manifest.get("client_id") != client_id:
            raise IdempotencyConflict("orphaned archive identity does not match its reservation")
        now = utc_now()
        with self._transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO runs(run_id,owner_id,client_id,visibility,state,request_json,"
                "continuation_of,archive_uri,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    owner_id,
                    client_id,
                    archived_request["visibility"],
                    RunState.QUEUED.value,
                    _json(archived_request),
                    continuation_of,
                    archive.uri,
                    manifest.get("created_at", now),
                    now,
                ),
            )
            self._outbox(connection, run_id, "ORPHANED_ARCHIVE_ADOPTED", {"run_id": run_id})
        return self.get_run(run_id)

    @staticmethod
    def _outbox(
        connection: sqlite3.Connection, run_id: str | None, event_type: str, payload: Mapping[str, Any]
    ) -> None:
        connection.execute(
            "INSERT INTO outbox(run_id,event_type,payload_json,created_at) VALUES(?,?,?,?)",
            (run_id, event_type, _json(payload), utc_now()),
        )

    def update_run(
        self,
        run_id: str,
        state: RunState | str | None = None,
        result: Mapping[str, Any] | None = None,
        owner_id: str | None = None,
        fencing_token: int | None = None,
        client_id: str | None = None,
    ) -> RunRecord:
        with self._transaction() as connection:
            row = self._row(connection, run_id, owner_id, client_id)
            current = RunState(row["state"])
            target = current if state is None else RunState(str(state))
            if current in TERMINAL_RUN_STATES:
                if target != current or (result is not None and _json(result) != row["result_json"]):
                    raise CatalogError(f"terminal run {run_id} is immutable")
                return self._record(row)
            if fencing_token is not None and fencing_token != row["fencing_token"]:
                raise StaleFencingToken(
                    f"run {run_id} fencing token is {row['fencing_token']}, not {fencing_token}"
                )
            if target != current and target.value not in _RUN_TRANSITIONS.get(current.value, set()):
                raise CatalogError(f"invalid run lifecycle transition {current.value} -> {target.value}")
            if target in TERMINAL_RUN_STATES and row["external_path"] is None:
                if not self.archive(run_id).sealed:
                    raise CatalogError("a native run must be sealed before entering a terminal state")
            result_json = row["result_json"] if result is None else _json(result)
            now = utc_now()
            if target in TERMINAL_RUN_STATES:
                connection.execute(
                    "UPDATE runs SET state=?,result_json=?,updated_at=?,lease_owner=NULL,"
                    "lease_token=NULL,lease_expires_at=NULL WHERE run_id=?",
                    (target.value, result_json, now, run_id),
                )
            else:
                connection.execute(
                    "UPDATE runs SET state=?,result_json=?,updated_at=? WHERE run_id=?",
                    (target.value, result_json, now, run_id),
                )
            self._outbox(connection, run_id, "RUN_UPDATED", {"state": target.value})
            return self._record(self._row(connection, run_id, owner_id, client_id))

    def complete_run(
        self,
        run_id: str,
        result: Mapping[str, Any],
        owner_id: str | None = None,
        fencing_token: int | None = None,
        client_id: str | None = None,
    ) -> RunRecord:
        current = self.get_run(run_id, owner_id, client_id)
        if current.state is RunState.QUEUED:
            self.update_run(run_id, RunState.RUNNING, owner_id=owner_id, fencing_token=fencing_token, client_id=client_id)
        archive = self.archive(run_id)
        self.add_artifact(
            run_id,
            "controller-result-v1",
            canonical_json(result) + b"\n",
            "application/json",
            owner_id=owner_id,
            relative_path="final/controller-result.v1.json",
            client_id=client_id,
        )
        archive.append_event("RUN_COMPLETED", {"result_path": "final/controller-result.v1.json"})
        verified = self.seal_run(run_id, owner_id=owner_id, client_id=client_id)
        if not verified.valid:
            raise ArchiveError("newly sealed run failed verification")
        return self.update_run(run_id, RunState.COMPLETED, result, owner_id, fencing_token, client_id)

    def seal_run(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> VerificationResult:
        """Seal the archive and record its manifest digest outside the archive.

        The seal manifest inventories the run directory and hashes itself, so an
        editor who rewrites a file and recomputes the manifest still produces a
        self-consistent archive. The digest recorded here lives in the catalog,
        which the archive cannot rewrite, and is what ``verify_run`` compares
        against. It is written once: a re-seal never overwrites it.
        """

        archive = self.archive(run_id)
        verified = archive.seal()
        if not verified.valid or not verified.seal_sha256:
            return verified
        engine = receipt_engine(load_engine_identity(archive))
        with self._transaction() as connection:
            connection.execute(
                "UPDATE runs SET seal_sha256=?,seal_engine_json=? "
                "WHERE run_id=? AND seal_sha256 IS NULL",
                (verified.seal_sha256, _json(engine), run_id),
            )
        return self._verified_against_record(
            verified, self.get_run(run_id, owner_id, client_id)
        )

    def acquire_lease(
        self, run_id: str, supervisor_id: str, ttl_seconds: int = 900
    ) -> Lease:
        if ttl_seconds < 1 or ttl_seconds > 86_400:
            raise CatalogError("ttl_seconds must be between 1 and 86400")
        now_dt = datetime.now(timezone.utc)
        expires = (now_dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="microseconds").replace("+00:00", "Z")
        token = secrets.token_urlsafe(32)
        with self._transaction() as connection:
            row = self._row(connection, run_id, None)
            if RunState(row["state"]) in TERMINAL_RUN_STATES:
                raise LeaseConflict("terminal runs cannot be leased")
            old_expiry = _parse_time(row["lease_expires_at"])
            if row["lease_owner"] and old_expiry and old_expiry > now_dt:
                raise LeaseConflict(f"run is actively leased by {row['lease_owner']}")
            fencing = int(row["fencing_token"]) + 1
            connection.execute(
                "UPDATE runs SET lease_owner=?,lease_token=?,lease_expires_at=?,fencing_token=?,updated_at=? "
                "WHERE run_id=?",
                (supervisor_id, token, expires, fencing, utc_now(), run_id),
            )
            self._outbox(connection, run_id, "LEASE_ACQUIRED", {"fencing_token": fencing})
        return Lease(run_id, supervisor_id, token, fencing, expires)

    def renew_lease(
        self,
        run_id: str,
        supervisor_id: str,
        token: str,
        ttl_seconds: int = 900,
    ) -> Lease:
        if ttl_seconds < 1 or ttl_seconds > 86_400:
            raise CatalogError("ttl_seconds must be between 1 and 86400")
        now_dt = datetime.now(timezone.utc)
        expires = (now_dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="microseconds").replace("+00:00", "Z")
        with self._transaction() as connection:
            row = self._row(connection, run_id, None)
            if row["lease_owner"] != supervisor_id or row["lease_token"] != token:
                raise LeaseConflict("lease ownership or token mismatch")
            if (_parse_time(row["lease_expires_at"]) or now_dt) <= now_dt:
                raise LeaseConflict("expired leases must be reacquired")
            connection.execute(
                "UPDATE runs SET lease_expires_at=?,updated_at=? WHERE run_id=?",
                (expires, utc_now(), run_id),
            )
            fencing = int(row["fencing_token"])
        return Lease(run_id, supervisor_id, token, fencing, expires)

    heartbeat = renew_lease

    def release_lease(self, run_id: str, supervisor_id: str, token: str) -> bool:
        with self._transaction() as connection:
            row = self._row(connection, run_id, None)
            if row["lease_owner"] != supervisor_id or row["lease_token"] != token:
                return False
            connection.execute(
                "UPDATE runs SET lease_owner=NULL,lease_token=NULL,lease_expires_at=NULL,updated_at=? "
                "WHERE run_id=?",
                (utc_now(), run_id),
            )
            self._outbox(connection, run_id, "LEASE_RELEASED", {})
            return True

    def save_checkpoint(
        self,
        run_id: str,
        checkpoint: Mapping[str, Any],
        owner_id: str | None = None,
        fencing_token: int | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        record = self.get_run(run_id, owner_id, client_id)
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("terminal run checkpoints are immutable")
        if self.archive(run_id).sealed:
            raise CatalogError("sealed run checkpoints are immutable")
        if fencing_token is not None and fencing_token != record.fencing_token:
            raise StaleFencingToken("stale checkpoint fencing token")
        envelope = {
            "schema_version": "runtime-checkpoint.v1",
            "run_id": run_id,
            "fencing_token": record.fencing_token,
            "saved_at": utc_now(),
            "checkpoint": dict(checkpoint),
        }
        self.archive(run_id).write_atomic("runtime/checkpoint.v1.json", envelope)
        with self._transaction() as connection:
            self._outbox(connection, run_id, "CHECKPOINT_SAVED", {"fencing_token": record.fencing_token})
        return envelope

    def save_controller_checkpoint(
        self,
        run_id: str,
        checkpoint: Mapping[str, Any],
        owner_id: str | None = None,
        fencing_token: int | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        """Persist a controller checkpoint and its graph as one recovery boundary.

        The archive lock serializes writers across MCP client processes.  The
        execution graph is changed inside an uncommitted SQLite transaction,
        then the complete reconstructible checkpoint is atomically replaced,
        and only then is SQLite committed.  Consequently a process death can
        leave either the previous checkpoint/graph pair or a checkpoint that is
        one forward transition ahead of SQLite.  Replaying that checkpoint
        deterministically catches SQLite up with the same attempt/session
        identities; SQLite can never commit a graph that is absent from the
        filesystem archive.
        """

        if not isinstance(checkpoint, Mapping):
            raise CatalogError("controller checkpoint must be an object")
        checkpoint_value = dict(checkpoint)
        checkpoint_run_id = checkpoint_value.get("run_id")
        if checkpoint_run_id is not None and checkpoint_run_id != run_id:
            raise CatalogError("controller checkpoint run_id mismatch")
        # Fail before acquiring storage locks if the value cannot be represented
        # by the archive's canonical JSON format.
        canonical_json(checkpoint_value)
        branches = checkpoint_value.get("branches", [])
        attempts = checkpoint_value.get("attempts", [])
        input_requests = checkpoint_value.get("pending_input_requests", [])
        input_bindings = checkpoint_value.get("input_bindings", [])
        if (
            not isinstance(branches, list)
            or not isinstance(attempts, list)
            or not isinstance(input_requests, list)
            or not isinstance(input_bindings, list)
        ):
            raise CatalogError(
                "controller checkpoint graph and input lifecycle fields must be arrays"
            )

        archive = self.archive(run_id)
        note_path = archive.path / "runtime" / "mode-resolution.v1.json"
        if note_path.is_file():
            try:
                note = json.loads(note_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                note = None
            if isinstance(note, dict):
                checkpoint_value.setdefault("mode_resolution", note)
        destination = archive._safe_relative("runtime/checkpoint.v1.json")
        with _ExclusiveFileLock(archive._lock_path):
            if archive.sealed:
                raise CatalogError("sealed run checkpoints are immutable")
            with self._transaction() as connection:
                row = self._row(connection, run_id, owner_id, client_id)
                if row["external_path"]:
                    raise CatalogError("external archives are read-only")
                if RunState(row["state"]) in TERMINAL_RUN_STATES:
                    raise CatalogError("terminal run checkpoints are immutable")
                if fencing_token is not None and fencing_token != row["fencing_token"]:
                    raise StaleFencingToken("stale checkpoint fencing token")

                graph_summary = self.sync_execution_graph(
                    run_id,
                    branches,
                    attempts,
                    owner_id=owner_id,
                    client_id=client_id,
                    fencing_token=fencing_token,
                    _connection=connection,
                )
                input_summary = self._sync_input_lifecycle(
                    connection,
                    run_id,
                    input_requests,
                    input_bindings,
                )
                saved_at = utc_now()
                envelope = {
                    "schema_version": "runtime-checkpoint.v1",
                    "run_id": run_id,
                    "fencing_token": int(row["fencing_token"]),
                    "saved_at": saved_at,
                    "checkpoint_sha256": sha256_bytes(canonical_json(checkpoint_value)),
                    "checkpoint": checkpoint_value,
                }
                # Do not call RunArchive.write_atomic while its process lock is
                # already held; Windows byte-range locks are not re-entrant.
                atomic_write(destination, canonical_json(envelope) + b"\n")
                self._outbox(
                    connection,
                    run_id,
                    "CHECKPOINT_SAVED",
                    {
                        "fencing_token": int(row["fencing_token"]),
                        "checkpoint_sha256": envelope["checkpoint_sha256"],
                        "graph": graph_summary,
                        "inputs": input_summary,
                    },
                )
        return envelope

    @staticmethod
    def _input_request_immutable(value: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: value.get(key)
            for key in (
                "schema_version",
                "request_id",
                "kind",
                "branch_id",
                "attempt_id",
                "followup_id",
                "prompt",
                "response_schema",
                "created_at",
            )
        }

    @staticmethod
    def _input_binding_immutable(value: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: value.get(key)
            for key in (
                "schema_version",
                "input_id",
                "request_id",
                "kind",
                "response",
                "supplied_at",
            )
        }

    def _sync_input_lifecycle(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        requests: Sequence[Mapping[str, Any]],
        bindings: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        """Monotonically mirror reconstructible checkpoint input state."""

        parsed_requests = [validate_pending_input_request(item) for item in requests]
        parsed_bindings = [validate_research_input_binding(item) for item in bindings]
        if len({item.request_id for item in parsed_requests}) != len(parsed_requests):
            raise CatalogError("controller checkpoint contains duplicate input request IDs")
        if len({item.input_id for item in parsed_bindings}) != len(parsed_bindings):
            raise CatalogError("controller checkpoint contains duplicate input binding IDs")
        if len({item.request_id for item in parsed_bindings}) != len(parsed_bindings):
            raise CatalogError("an input request may have only one binding")
        requests_by_id = {item.request_id: item for item in parsed_requests}
        if any(item.request_id not in requests_by_id for item in parsed_bindings):
            raise CatalogError("input binding references an unknown checkpoint request")

        inserted_requests = updated_requests = inserted_bindings = updated_bindings = 0
        rank = {"OPEN": 0, "BOUND": 1, "CONSUMED": 2}
        for request in parsed_requests:
            payload = request.to_dict()
            current = connection.execute(
                "SELECT * FROM pending_input_requests WHERE run_id=? AND request_id=?",
                (run_id, request.request_id),
            ).fetchone()
            if current is None:
                connection.execute(
                    "INSERT INTO pending_input_requests VALUES(?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        request.request_id,
                        str(request.kind),
                        str(request.state),
                        _json(payload),
                        request.bound_input_id,
                        request.created_at,
                        utc_now(),
                    ),
                )
                inserted_requests += 1
                continue
            previous = _decode(current["payload_json"])
            if self._input_request_immutable(previous) != self._input_request_immutable(payload):
                raise CatalogError(f"input request identity changed: {request.request_id}")
            if rank[str(request.state)] < rank[current["state"]]:
                raise CatalogError(f"input request lifecycle regressed: {request.request_id}")
            if rank[str(request.state)] > rank[current["state"]]:
                connection.execute(
                    "UPDATE pending_input_requests SET state=?,payload_json=?,bound_input_id=?,updated_at=? "
                    "WHERE run_id=? AND request_id=?",
                    (
                        str(request.state),
                        _json(payload),
                        request.bound_input_id,
                        utc_now(),
                        run_id,
                        request.request_id,
                    ),
                )
                updated_requests += 1
            elif previous != payload:
                raise CatalogError(f"input request same-state payload changed: {request.request_id}")

        for binding in parsed_bindings:
            request = requests_by_id[binding.request_id]
            if str(request.kind) != str(binding.kind):
                raise CatalogError("input request and binding kinds differ")
            if request.bound_input_id != binding.input_id:
                raise CatalogError("input request does not name its exact binding")
            if str(request.state) != str(binding.state):
                raise CatalogError("input request and binding lifecycle states differ")
            payload = binding.to_dict()
            current = connection.execute(
                "SELECT * FROM input_bindings WHERE run_id=? AND input_id=?",
                (run_id, binding.input_id),
            ).fetchone()
            if current is None:
                connection.execute(
                    "INSERT INTO input_bindings VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        binding.input_id,
                        binding.request_id,
                        str(binding.kind),
                        str(binding.state),
                        _json(payload),
                        binding.supplied_at,
                        binding.consumed_at,
                        binding.consumed_by_attempt_id,
                    ),
                )
                inserted_bindings += 1
                continue
            previous = _decode(current["payload_json"])
            if self._input_binding_immutable(previous) != self._input_binding_immutable(payload):
                raise CatalogError(f"input binding identity changed: {binding.input_id}")
            if rank[str(binding.state)] < rank[current["state"]]:
                raise CatalogError(f"input binding lifecycle regressed: {binding.input_id}")
            if rank[str(binding.state)] > rank[current["state"]]:
                connection.execute(
                    "UPDATE input_bindings SET state=?,payload_json=?,consumed_at=?,"
                    "consumed_by_attempt_id=? WHERE run_id=? AND input_id=?",
                    (
                        str(binding.state),
                        _json(payload),
                        binding.consumed_at,
                        binding.consumed_by_attempt_id,
                        run_id,
                        binding.input_id,
                    ),
                )
                updated_bindings += 1
            elif previous != payload:
                raise CatalogError(f"input binding same-state payload changed: {binding.input_id}")
        return {
            "inserted_requests": inserted_requests,
            "updated_requests": updated_requests,
            "inserted_bindings": inserted_bindings,
            "updated_bindings": updated_bindings,
        }

    def list_pending_input_requests(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> list[Mapping[str, Any]]:
        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM pending_input_requests WHERE run_id=? ORDER BY created_at,request_id",
                (run_id,),
            ).fetchall()
        return [validate_pending_input_request(_decode(row["payload_json"])).to_dict() for row in rows]

    def list_input_bindings(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> list[Mapping[str, Any]]:
        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM input_bindings WHERE run_id=? ORDER BY supplied_at,input_id",
                (run_id,),
            ).fetchall()
        return [validate_research_input_binding(_decode(row["payload_json"])).to_dict() for row in rows]

    def load_checkpoint(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> Mapping[str, Any] | None:
        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            return None
        path = self.archive(run_id).path / "runtime" / "checkpoint.v1.json"
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArchiveError(f"runtime checkpoint is unreadable: {exc}") from exc
        if not isinstance(value, Mapping):
            raise ArchiveError("runtime checkpoint envelope must be an object")
        if value.get("schema_version") != "runtime-checkpoint.v1":
            raise ArchiveError("runtime checkpoint schema_version mismatch")
        if value.get("run_id") != run_id:
            raise ArchiveError("runtime checkpoint run_id mismatch")
        checkpoint = value.get("checkpoint")
        if not isinstance(checkpoint, Mapping):
            raise ArchiveError("runtime checkpoint payload must be an object")
        claimed_hash = value.get("checkpoint_sha256")
        if claimed_hash is not None and claimed_hash != sha256_bytes(
            canonical_json(checkpoint)
        ):
            raise ArchiveError("runtime checkpoint hash mismatch")
        return dict(checkpoint)

    def record_branch(
        self,
        run_id: str,
        branch: EvidenceBranch,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> EvidenceBranch:
        branch = validate_evidence_branch(branch)
        record = self.get_run(run_id, owner_id, client_id)
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("cannot add a branch to a terminal run")
        if str(branch.status) != BranchStatus.PENDING.value:
            raise CatalogError("new branches must begin in PENDING")
        if not branch.idempotency_key:
            raise CatalogError("branch idempotency_key is required")
        now = utc_now()
        payload = branch.to_dict()
        payload["schema_version"] = "evidence-branch.v1"
        payload["created_at"] = payload.get("created_at") or now
        payload["updated_at"] = payload.get("updated_at") or now
        with self._transaction() as connection:
            try:
                connection.execute(
                    "INSERT INTO branches VALUES(?,?,?,?,?,?,?)",
                    (
                        run_id,
                        branch.branch_id,
                        _json(payload),
                        str(branch.status),
                        branch.idempotency_key,
                        payload["created_at"],
                        payload["updated_at"],
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise IdempotencyConflict(f"branch identity already exists: {exc}") from exc
            self._outbox(connection, run_id, "BRANCH_RECORDED", {"branch_id": branch.branch_id})
        self.archive(run_id).append_event("BRANCH_RECORDED", payload)
        return branch

    def update_branch(
        self,
        run_id: str,
        branch: EvidenceBranch,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> EvidenceBranch:
        branch = validate_evidence_branch(branch)
        self.get_run(run_id, owner_id, client_id)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM branches WHERE run_id=? AND branch_id=?", (run_id, branch.branch_id)
            ).fetchone()
            if row is None:
                raise CatalogError(f"unknown branch {branch.branch_id}")
            if row["status"] in _BRANCH_TERMINAL:
                raise CatalogError(f"terminal branch {branch.branch_id} is immutable")
            if str(branch.status) not in _BRANCH_TRANSITIONS.get(row["status"], set()):
                raise CatalogError(
                    f"invalid branch lifecycle transition {row['status']} -> {branch.status}"
                )
            payload = branch.to_dict()
            payload["schema_version"] = "evidence-branch.v1"
            payload["created_at"] = _decode(row["payload_json"]).get("created_at")
            payload["updated_at"] = utc_now()
            connection.execute(
                "UPDATE branches SET payload_json=?,status=?,updated_at=? WHERE run_id=? AND branch_id=?",
                (_json(payload), str(branch.status), payload["updated_at"], run_id, branch.branch_id),
            )
            self._outbox(connection, run_id, "BRANCH_UPDATED", {"branch_id": branch.branch_id, "status": str(branch.status)})
        self.archive(run_id).append_event("BRANCH_UPDATED", payload)
        return branch

    def record_attempt(
        self,
        run_id: str,
        attempt: BranchAttempt,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> BranchAttempt:
        attempt = validate_branch_attempt(attempt)
        record = self.get_run(run_id, owner_id, client_id)
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("cannot add an attempt to a terminal run")
        if str(attempt.status) != "PLANNED":
            raise CatalogError("new attempts must begin in PLANNED")
        if not attempt.idempotency_key:
            raise CatalogError("attempt idempotency_key is required")
        payload = attempt.to_dict()
        payload["schema_version"] = "branch-attempt.v1"
        now = utc_now()
        with self._transaction() as connection:
            branch_row = connection.execute(
                "SELECT payload_json FROM branches WHERE run_id=? AND branch_id=?",
                (run_id, attempt.branch_id),
            ).fetchone()
            if branch_row is None:
                raise CatalogError(f"attempt {attempt.attempt_id} references unknown branch")
            self._validate_attempt_profile_archive(
                connection,
                run_id,
                attempt,
                str(_decode(branch_row["payload_json"])["capability"]),
            )
            try:
                connection.execute(
                    "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        attempt.attempt_id,
                        attempt.branch_id,
                        _json(payload),
                        str(attempt.status),
                        attempt.idempotency_key,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise IdempotencyConflict(f"attempt identity already exists: {exc}") from exc
            self._outbox(connection, run_id, "ATTEMPT_RECORDED", {"attempt_id": attempt.attempt_id})
        self.archive(run_id).append_event("ATTEMPT_RECORDED", payload)
        return attempt

    def update_attempt(
        self,
        run_id: str,
        attempt: BranchAttempt,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> BranchAttempt:
        attempt = validate_branch_attempt(attempt)
        self.get_run(run_id, owner_id, client_id)
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM attempts WHERE run_id=? AND attempt_id=?", (run_id, attempt.attempt_id)
            ).fetchone()
            if row is None:
                raise CatalogError(f"unknown attempt {attempt.attempt_id}")
            if row["status"] in _ATTEMPT_TERMINAL:
                raise CatalogError(f"terminal attempt {attempt.attempt_id} is immutable")
            current = _decode(row["payload_json"])
            incoming = attempt.to_dict()
            if _identity_changed(current, incoming, _ATTEMPT_IDENTITY_FIELDS):
                raise CatalogError(f"attempt {attempt.attempt_id} identity/model/session is immutable")
            if current.get("resolved_model") not in {None, incoming.get("resolved_model")}:
                raise CatalogError(f"attempt {attempt.attempt_id} resolved model is immutable")
            if str(attempt.status) not in _ATTEMPT_TRANSITIONS.get(row["status"], set()):
                raise CatalogError(
                    f"invalid attempt lifecycle transition {row['status']} -> {attempt.status}"
                )
            branch_row = connection.execute(
                "SELECT payload_json FROM branches WHERE run_id=? AND branch_id=?",
                (run_id, attempt.branch_id),
            ).fetchone()
            if branch_row is None:
                raise CatalogError(f"attempt {attempt.attempt_id} references unknown branch")
            self._validate_attempt_profile_archive(
                connection,
                run_id,
                attempt,
                str(_decode(branch_row["payload_json"])["capability"]),
            )
            payload = incoming
            payload["schema_version"] = "branch-attempt.v1"
            connection.execute(
                "UPDATE attempts SET payload_json=?,status=?,updated_at=? WHERE run_id=? AND attempt_id=?",
                (_json(payload), str(attempt.status), utc_now(), run_id, attempt.attempt_id),
            )
            self._outbox(connection, run_id, "ATTEMPT_UPDATED", {"attempt_id": attempt.attempt_id, "status": str(attempt.status)})
        self.archive(run_id).append_event("ATTEMPT_UPDATED", payload)
        return attempt

    def list_branches(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> list[EvidenceBranch]:
        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM branches WHERE run_id=? ORDER BY created_at,branch_id",
                (run_id,),
            ).fetchall()
        return [validate_evidence_branch(_decode(row["payload_json"])) for row in rows]

    def list_attempts(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> list[BranchAttempt]:
        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM attempts WHERE run_id=? ORDER BY created_at,attempt_id",
                (run_id,),
            ).fetchall()
        return [validate_branch_attempt(_decode(row["payload_json"])) for row in rows]

    def _profile_artifact_json(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        artifact_id: str,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        row = connection.execute(
            "SELECT * FROM artifacts WHERE run_id=? AND artifact_id=?",
            (run_id, artifact_id),
        ).fetchone()
        if row is None:
            raise CatalogError(f"required profile artifact is not archived: {artifact_id}")
        archive = self.archive(run_id)
        path = archive._safe_relative(row["relative_path"])
        cursor = path
        while cursor != archive.path:
            if archive._is_link_or_reparse(cursor):
                raise ArchiveError("profile artifact path contains a symlink/reparse point")
            cursor = cursor.parent
        if not path.is_file():
            raise ArchiveError(f"profile artifact bytes are missing: {row['relative_path']}")
        content = path.read_bytes()
        if sha256_bytes(content) != row["sha256"] or len(content) != row["size"]:
            raise ArchiveError(f"profile artifact has drifted: {artifact_id}")
        try:
            value = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArchiveError(f"profile artifact is not canonical JSON: {artifact_id}") from exc
        if not isinstance(value, Mapping):
            raise ArchiveError(f"profile artifact must contain an object: {artifact_id}")
        return dict(row), value

    def _validate_attempt_profile_archive(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        attempt: BranchAttempt,
        branch_capability: str,
    ) -> None:
        if attempt.profile_ref is None:
            return
        profile_ref = dict(attempt.profile_ref)
        snapshot_id = _profile_snapshot_artifact_id(
            profile_ref["profile_id"], profile_ref["version"]
        )
        snapshot_row, snapshot_value = self._profile_artifact_json(
            connection, run_id, snapshot_id
        )
        snapshot = validate_specialist_profile_snapshot(snapshot_value)
        expected_ref = {
            "profile_id": snapshot["profile_id"],
            "version": snapshot["version"],
            "content_sha256": snapshot["content_sha256"],
            "selection_reason": profile_ref["selection_reason"],
        }
        if "qualification_state" in snapshot:
            expected_ref["qualification_state"] = snapshot["qualification_state"]
        if snapshot.get("human_review_required") is True:
            expected_ref["human_review_required"] = True
        if profile_ref != expected_ref:
            raise CatalogError("attempt profile_ref does not match its archived snapshot")
        if snapshot["capability"] != branch_capability:
            raise CatalogError(
                "attempt profile capability does not match its evidence branch capability"
            )
        selection_id = _profile_selection_artifact_id(attempt.attempt_id)
        _, receipt = self._profile_artifact_json(connection, run_id, selection_id)
        if (
            receipt.get("schema_version") != "profile-selection-receipt.v1"
            or receipt.get("run_id") != run_id
            or receipt.get("branch_id") != attempt.branch_id
            or receipt.get("attempt_id") != attempt.attempt_id
            or receipt.get("profile_ref") != profile_ref
            or receipt.get("snapshot_artifact", {}).get("artifact_id") != snapshot_id
            or receipt.get("snapshot_artifact", {}).get("sha256") != snapshot_row["sha256"]
        ):
            raise CatalogError("attempt profile selection receipt does not match the execution graph")

    def sync_execution_graph(
        self,
        run_id: str,
        branches: Sequence[EvidenceBranch | Mapping[str, Any]],
        attempts: Sequence[BranchAttempt | Mapping[str, Any]],
        owner_id: str | None = None,
        client_id: str | None = None,
        fencing_token: int | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> Mapping[str, Any]:
        """Crash-safe, idempotent upsert of a controller checkpoint graph.

        Only initial states may be inserted; existing entities can move only one
        of the declared forward transitions.  Replaying the exact checkpoint is
        a no-op, including for terminal entities.
        """

        normalized_branches = [validate_evidence_branch(value) for value in branches]
        normalized_attempts = [validate_branch_attempt(value) for value in attempts]
        branch_ids = [value.branch_id for value in normalized_branches]
        attempt_ids = [value.attempt_id for value in normalized_attempts]
        if len(branch_ids) != len(set(branch_ids)):
            raise CatalogError("execution graph contains duplicate branch ids")
        if len(attempt_ids) != len(set(attempt_ids)):
            raise CatalogError("execution graph contains duplicate attempt ids")
        branch_set = set(branch_ids)
        if any(value.branch_id not in branch_set for value in normalized_attempts):
            # The referenced branch may have been persisted in an earlier wave;
            # check inside the transaction before rejecting.
            pass

        inserted_branches = updated_branches = inserted_attempts = updated_attempts = 0
        transaction = (
            nullcontext(_connection)
            if _connection is not None
            else self._transaction()
        )
        with transaction as connection:
            run_row = self._row(connection, run_id, owner_id, client_id)
            if RunState(run_row["state"]) in TERMINAL_RUN_STATES:
                raise CatalogError("cannot sync a terminal run")
            if fencing_token is not None and fencing_token != run_row["fencing_token"]:
                raise StaleFencingToken("stale execution-graph fencing token")

            for branch in normalized_branches:
                payload = branch.to_dict()
                row = connection.execute(
                    "SELECT * FROM branches WHERE run_id=? AND branch_id=?", (run_id, branch.branch_id)
                ).fetchone()
                if row is None:
                    if str(branch.status) != BranchStatus.PENDING.value:
                        raise CatalogError(f"new branch {branch.branch_id} must begin PENDING")
                    created_at = branch.created_at or utc_now()
                    payload["created_at"] = created_at
                    payload["updated_at"] = branch.updated_at or created_at
                    try:
                        connection.execute(
                            "INSERT INTO branches VALUES(?,?,?,?,?,?,?)",
                            (
                                run_id,
                                branch.branch_id,
                                _json(payload),
                                str(branch.status),
                                branch.idempotency_key,
                                payload["created_at"],
                                payload["updated_at"],
                            ),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise IdempotencyConflict(f"branch identity already exists: {exc}") from exc
                    inserted_branches += 1
                    continue
                current_payload = _decode(row["payload_json"])
                current_semantic = {
                    key: value for key, value in current_payload.items() if key not in {"created_at", "updated_at"}
                }
                incoming_semantic = {
                    key: value for key, value in payload.items() if key not in {"created_at", "updated_at"}
                }
                if current_semantic == incoming_semantic:
                    continue
                if _identity_changed(current_payload, payload, _BRANCH_IDENTITY_FIELDS):
                    raise CatalogError(f"branch {branch.branch_id} identity/lineage is immutable")
                if row["status"] in _BRANCH_TERMINAL:
                    raise CatalogError(f"terminal branch {branch.branch_id} is immutable")
                if str(branch.status) != row["status"] and str(branch.status) not in _BRANCH_TRANSITIONS.get(row["status"], set()):
                    raise CatalogError(
                        f"invalid branch lifecycle transition {row['status']} -> {branch.status}"
                    )
                payload["created_at"] = current_payload["created_at"]
                payload["updated_at"] = utc_now()
                connection.execute(
                    "UPDATE branches SET payload_json=?,status=?,updated_at=? WHERE run_id=? AND branch_id=?",
                    (_json(payload), str(branch.status), payload["updated_at"], run_id, branch.branch_id),
                )
                updated_branches += 1

            persisted_branch_payloads = {
                row["branch_id"]: _decode(row["payload_json"])
                for row in connection.execute(
                    "SELECT branch_id,payload_json FROM branches WHERE run_id=?", (run_id,)
                ).fetchall()
            }
            for attempt in normalized_attempts:
                if attempt.branch_id not in persisted_branch_payloads:
                    raise CatalogError(
                        f"attempt {attempt.attempt_id} references unknown branch {attempt.branch_id}"
                    )
                payload = attempt.to_dict()
                row = connection.execute(
                    "SELECT * FROM attempts WHERE run_id=? AND attempt_id=?",
                    (run_id, attempt.attempt_id),
                ).fetchone()
                if row is None:
                    if str(attempt.status) != "PLANNED":
                        raise CatalogError(f"new attempt {attempt.attempt_id} must begin PLANNED")
                    self._validate_attempt_profile_archive(
                        connection,
                        run_id,
                        attempt,
                        str(persisted_branch_payloads[attempt.branch_id]["capability"]),
                    )
                    try:
                        connection.execute(
                            "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)",
                            (
                                run_id,
                                attempt.attempt_id,
                                attempt.branch_id,
                                _json(payload),
                                str(attempt.status),
                                attempt.idempotency_key,
                                utc_now(),
                                utc_now(),
                            ),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise IdempotencyConflict(f"attempt identity already exists: {exc}") from exc
                    inserted_attempts += 1
                    continue
                current_payload = _decode(row["payload_json"])
                if current_payload == payload:
                    continue
                if _identity_changed(current_payload, payload, _ATTEMPT_IDENTITY_FIELDS):
                    raise CatalogError(f"attempt {attempt.attempt_id} identity/model/session is immutable")
                self._validate_attempt_profile_archive(
                    connection,
                    run_id,
                    attempt,
                    str(persisted_branch_payloads[attempt.branch_id]["capability"]),
                )
                if current_payload.get("resolved_model") not in {None, payload.get("resolved_model")}:
                    raise CatalogError(f"attempt {attempt.attempt_id} resolved model is immutable")
                if row["status"] in _ATTEMPT_TERMINAL:
                    if row["status"] == "COMPLETED" and _terminal_attempt_enrichment(current_payload, payload):
                        connection.execute(
                            "UPDATE attempts SET payload_json=?,updated_at=? WHERE run_id=? AND attempt_id=?",
                            (_json(payload), utc_now(), run_id, attempt.attempt_id),
                        )
                        updated_attempts += 1
                        continue
                    raise CatalogError(f"terminal attempt {attempt.attempt_id} is immutable")
                if str(attempt.status) != row["status"] and str(attempt.status) not in _ATTEMPT_TRANSITIONS.get(row["status"], set()):
                    raise CatalogError(
                        f"invalid attempt lifecycle transition {row['status']} -> {attempt.status}"
                    )
                connection.execute(
                    "UPDATE attempts SET payload_json=?,status=?,updated_at=? WHERE run_id=? AND attempt_id=?",
                    (_json(payload), str(attempt.status), utc_now(), run_id, attempt.attempt_id),
                )
                updated_attempts += 1

            summary = {
                "inserted_branches": inserted_branches,
                "updated_branches": updated_branches,
                "inserted_attempts": inserted_attempts,
                "updated_attempts": updated_attempts,
            }
            if any(summary.values()):
                self._outbox(connection, run_id, "EXECUTION_GRAPH_SYNCED", summary)
        return summary

    def add_input(
        self,
        run_id: str,
        owner_id: str,
        input_payload: Mapping[str, Any],
        idempotency_key: str,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        if set(input_payload) != {"request_id", "response"}:
            raise CatalogError("research input requires exactly request_id and response")
        request_id = str(input_payload.get("request_id", ""))
        response = input_payload.get("response")
        if not request_id or not isinstance(response, Mapping):
            raise CatalogError("research input request_id and response object are required")
        self.get_run(run_id, owner_id, client_id)
        reservation = self.reserve_mutation(
            owner_id, "provide_research_input", idempotency_key, {"run_id": run_id, "input": dict(input_payload)}
        )
        if reservation.is_replay:
            if reservation.status == "PENDING":
                reservation = self.wait_mutation(
                    owner_id, "provide_research_input", idempotency_key
                )
            if reservation.status == "COMPLETE":
                return {**dict(reservation.result), "_idempotency_replay": True}
            if reservation.status == "FAILED":
                raise CatalogError(
                    "idempotent input previously failed: "
                    + (reservation.error or "unknown failure")
                )
            raise CatalogError("idempotent input is still pending")
        try:
            supplied_at = utc_now()
            input_id = "input:" + sha256_bytes(
                canonical_json(
                    {
                        "run_id": run_id,
                        "request_id": request_id,
                        "owner_id": owner_id,
                        "idempotency_key": idempotency_key,
                    }
                )
            )[:24]
            with self._transaction() as connection:
                row = self._row(connection, run_id, owner_id, client_id)
                if RunState(row["state"]) in TERMINAL_RUN_STATES:
                    raise CatalogError("cannot add input to a terminal run")
                if row["state"] != RunState.WAITING_FOR_INPUT.value:
                    raise CatalogError(
                        "research input may only bind an OPEN request while the run is WAITING_FOR_INPUT"
                    )
                request_row = connection.execute(
                    "SELECT * FROM pending_input_requests WHERE run_id=? AND request_id=?",
                    (run_id, request_id),
                ).fetchone()
                if request_row is None:
                    raise CatalogError(f"unknown pending input request {request_id}")
                if request_row["state"] != "OPEN":
                    raise CatalogError(f"pending input request {request_id} is not OPEN")
                request = validate_pending_input_request(_decode(request_row["payload_json"]))
                binding = validate_research_input_binding(
                    ResearchInputBinding(
                        input_id=input_id,
                        request_id=request_id,
                        kind=request.kind,
                        response=dict(response),
                        supplied_at=supplied_at,
                    )
                )
                bound_request = validate_pending_input_request(
                    replace(
                        request,
                        state="BOUND",
                        bound_input_id=binding.input_id,
                        bound_at=binding.supplied_at,
                    )
                )
                connection.execute(
                    "INSERT INTO input_bindings VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        binding.input_id,
                        binding.request_id,
                        str(binding.kind),
                        str(binding.state),
                        _json(binding.to_dict()),
                        binding.supplied_at,
                        None,
                        None,
                    ),
                )
                changed = connection.execute(
                    "UPDATE pending_input_requests SET state='BOUND',payload_json=?,"
                    "bound_input_id=?,updated_at=? WHERE run_id=? AND request_id=? AND state='OPEN'",
                    (
                        _json(bound_request.to_dict()),
                        binding.input_id,
                        supplied_at,
                        run_id,
                        request_id,
                    ),
                ).rowcount
                if changed != 1:
                    raise CatalogError("pending input request was concurrently bound")
                remaining = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM pending_input_requests WHERE run_id=? AND state='OPEN'",
                        (run_id,),
                    ).fetchone()[0]
                )
                target_state = (
                    RunState.PAUSED.value
                    if remaining == 0
                    else RunState.WAITING_FOR_INPUT.value
                )
                connection.execute(
                    "UPDATE runs SET state=?,updated_at=? WHERE run_id=?",
                    (target_state, supplied_at, run_id),
                )
                self._outbox(
                    connection,
                    run_id,
                    "INPUT_BOUND",
                    {
                        "input_id": binding.input_id,
                        "request_id": request_id,
                        "remaining_open_requests": remaining,
                    },
                )
                item = binding.to_dict()
                self.archive(run_id).write_once(
                    f"runtime/inputs/input-{sha256_bytes(binding.input_id.encode())[:24]}.json",
                    canonical_json(item) + b"\n",
                )
                self.archive(run_id).append_event(
                    "INPUT_BOUND",
                    {"input_id": binding.input_id, "request_id": request_id},
                    event_id=f"evt-input-bound:{sha256_bytes(binding.input_id.encode())[:24]}",
                )
                changed = connection.execute(
                    "UPDATE mutations SET status='COMPLETE',result_json=?,token=NULL,updated_at=? "
                    "WHERE owner_id=? AND operation='provide_research_input' AND "
                    "idempotency_key=? AND token=? AND status='PENDING'",
                    (
                        _json(item),
                        utc_now(),
                        owner_id,
                        idempotency_key,
                        reservation.token,
                    ),
                ).rowcount
                if changed != 1:
                    raise CatalogError("input mutation reservation is no longer owned")
            return {**item, "_idempotency_replay": False}
        except Exception as exc:
            self.fail_mutation(reservation, str(exc))
            raise

    def prepare_resume(
        self,
        run_id: str,
        owner_id: str,
        idempotency_key: str,
        client_id: str | None = None,
    ) -> tuple[RunRecord, bool]:
        """Atomically publish PAUSED -> RUNNING and elect one launcher."""

        self.get_run(run_id, owner_id, client_id)
        reservation = self.reserve_mutation(
            owner_id,
            "resume_research",
            idempotency_key,
            {"run_id": run_id},
        )
        if reservation.is_replay:
            if reservation.status == "PENDING":
                reservation = self.wait_mutation(
                    owner_id, "resume_research", idempotency_key
                )
            if reservation.status == "FAILED":
                raise CatalogError(
                    "idempotent resume previously failed: "
                    + (reservation.error or "unknown failure")
                )
            if reservation.status != "COMPLETE":
                raise CatalogError("idempotent resume is still pending")
            # The mutation receipt elects the launcher; callers always receive
            # live state rather than the historical response cached at launch.
            return self.get_run(run_id, owner_id, client_id), False
        try:
            with self._transaction() as connection:
                row = self._row(connection, run_id, owner_id, client_id)
                current = RunState(row["state"])
                if current in TERMINAL_RUN_STATES:
                    raise CatalogError(
                        "resume_research only accepts PAUSED runs; use continue_research"
                    )
                if current is not RunState.PAUSED:
                    raise CatalogError(
                        f"resume_research requires PAUSED, not {current.value}"
                    )
                if row["lease_owner"]:
                    raise LeaseConflict("a PAUSED run unexpectedly retains an active lease")
                open_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM pending_input_requests WHERE run_id=? AND state='OPEN'",
                        (run_id,),
                    ).fetchone()[0]
                )
                bound_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM input_bindings WHERE run_id=? AND state='BOUND'",
                        (run_id,),
                    ).fetchone()[0]
                )
                if open_count or not bound_count:
                    raise CatalogError(
                        "resume_research requires all pending requests to be bound"
                    )
                connection.execute(
                    "UPDATE runs SET state=?,updated_at=? WHERE run_id=?",
                    (RunState.RUNNING.value, utc_now(), run_id),
                )
                self._outbox(
                    connection,
                    run_id,
                    "RUN_RESUMED",
                    {"bound_input_count": bound_count},
                )
                result = {"run_id": run_id, "launch": True}
                self.archive(run_id).append_event(
                    "RUN_RESUMED",
                    {"bound_input_count": bound_count},
                    event_id=(
                        "evt-run-resumed:"
                        + sha256_bytes(
                            canonical_json(
                                {
                                    "run_id": run_id,
                                    "owner_id": owner_id,
                                    "idempotency_key": idempotency_key,
                                }
                            )
                        )[:24]
                    ),
                )
                changed = connection.execute(
                    "UPDATE mutations SET status='COMPLETE',result_json=?,token=NULL,updated_at=? "
                    "WHERE owner_id=? AND operation='resume_research' AND idempotency_key=? "
                    "AND token=? AND status='PENDING'",
                    (
                        _json(result),
                        utc_now(),
                        owner_id,
                        idempotency_key,
                        reservation.token,
                    ),
                ).rowcount
                if changed != 1:
                    raise CatalogError("resume mutation reservation is no longer owned")
            return self.get_run(run_id, owner_id, client_id), True
        except Exception as exc:
            self.fail_mutation(reservation, str(exc))
            raise

    def request_cancel(
        self,
        run_id: str,
        owner_id: str,
        idempotency_key: str,
        reason: str | None = None,
        client_id: str | None = None,
    ) -> RunRecord:
        payload = {"run_id": run_id, "reason": reason}
        self.get_run(run_id, owner_id, client_id)
        reservation = self.reserve_mutation(owner_id, "cancel_research", idempotency_key, payload)
        if reservation.is_replay:
            if reservation.status == "PENDING":
                reservation = self.wait_mutation(owner_id, "cancel_research", idempotency_key)
            if reservation.status == "FAILED":
                raise CatalogError(
                    "idempotent cancel previously failed: "
                    + (reservation.error or "unknown failure")
                )
            return self.get_run(run_id, owner_id, client_id)
        try:
            with self._transaction() as connection:
                row = self._row(connection, run_id, owner_id, client_id)
                if RunState(row["state"]) in TERMINAL_RUN_STATES:
                    raise CatalogError("cannot cancel a terminal run")
                connection.execute(
                    "UPDATE runs SET cancel_requested=1,updated_at=? WHERE run_id=?",
                    (utc_now(), run_id),
                )
                self._outbox(connection, run_id, "CANCEL_REQUESTED", {"reason": reason})
            self.archive(run_id).append_event("CANCEL_REQUESTED", {"reason": reason})
            self.complete_mutation(reservation, {"run_id": run_id, "cancel_requested": True})
            return self.get_run(run_id, owner_id, client_id)
        except Exception as exc:
            self.fail_mutation(reservation, str(exc))
            raise

    def add_evidence(
        self,
        run_id: str,
        evidence_id: str,
        text: str,
        source_uri: str | None,
        payload: Mapping[str, Any],
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> None:
        record = self.get_run(run_id, owner_id, client_id)
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("terminal evidence is immutable")
        durable = {
            "schema_version": "indexed-evidence.v1",
            "run_id": run_id,
            "evidence_id": evidence_id,
            "text": text,
            "source_uri": source_uri,
            "payload": dict(payload),
            "created_at": utc_now(),
        }
        evidence_file = _storage_name(evidence_id, "evidence")
        durable_path = self.archive(run_id).path / "runtime" / "evidence" / evidence_file
        if durable_path.is_file():
            existing_durable = json.loads(durable_path.read_text(encoding="utf-8"))
            comparable_existing = {key: value for key, value in existing_durable.items() if key != "created_at"}
            comparable_new = {key: value for key, value in durable.items() if key != "created_at"}
            if comparable_existing != comparable_new:
                raise IdempotencyConflict(f"evidence {evidence_id} already exists with different content")
            durable = existing_durable
        else:
            self.archive(run_id).write_once(f"runtime/evidence/{evidence_file}", canonical_json(durable) + b"\n")
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM evidence WHERE run_id=? AND evidence_id=?", (run_id, evidence_id)
            ).fetchone()
            if existing is not None:
                if (
                    existing["text"] != text
                    or existing["source_uri"] != source_uri
                    or existing["payload_json"] != _json(payload)
                ):
                    raise IdempotencyConflict(
                        f"evidence {evidence_id} already exists with different content"
                    )
                return
            connection.execute(
                "INSERT INTO evidence VALUES(?,?,?,?,?,?)",
                (run_id, evidence_id, text, source_uri, _json(payload), durable["created_at"]),
            )
            connection.execute(
                "INSERT INTO evidence_fts(run_id,evidence_id,text,source_uri) VALUES(?,?,?,?)",
                (run_id, evidence_id, text, source_uri),
            )
            self._outbox(connection, run_id, "EVIDENCE_ADDED", {"evidence_id": evidence_id})

    def search_evidence(
        self,
        query: str,
        owner_id: str | None = None,
        run_id: str | None = None,
        limit: int = 20,
        client_id: str | None = None,
    ) -> list[Mapping[str, Any]]:
        if owner_id is not None and client_id is None:
            raise CatalogError("client_id is required for owner-scoped evidence search")
        if not query.strip():
            raise CatalogError("search query must be non-empty")
        sql = (
            "SELECT e.*, bm25(evidence_fts) AS rank FROM evidence_fts "
            "JOIN evidence e USING(run_id,evidence_id) JOIN runs r USING(run_id) "
            "WHERE evidence_fts MATCH ?"
        )
        params: list[Any] = [query]
        if run_id:
            sql += " AND e.run_id=?"
            params.append(run_id)
        if owner_id:
            sql += " AND r.owner_id=? AND (r.visibility='shared' OR r.client_id=?)"
            params.extend([owner_id, client_id])
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        with self._connection() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [
            {
                "run_id": row["run_id"],
                "evidence_id": row["evidence_id"],
                "text": row["text"],
                "source_uri": row["source_uri"],
                "payload": _decode(row["payload_json"]),
                "rank": row["rank"],
            }
            for row in rows
        ]

    def add_artifact(
        self,
        run_id: str,
        artifact_id: str,
        content: bytes | str,
        media_type: str,
        owner_id: str | None = None,
        relative_path: str | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            raise CatalogError("external archives are read-only")
        relative = relative_path or f"artifacts/{artifact_id}"
        raw_content = content if isinstance(content, bytes) else content.encode("utf-8")
        expected = {
            "relative_path": self.archive(run_id)._safe_relative(relative).relative_to(
                self.archive(run_id).path
            ).as_posix(),
            "media_type": media_type,
            "sha256": sha256_bytes(raw_content),
            "size": len(raw_content),
        }
        metadata = self.archive(run_id).write_once(relative, raw_content)
        durable_metadata = {
            "schema_version": "artifact-index-entry.v1",
            "run_id": run_id,
            "artifact_id": artifact_id,
            "relative_path": metadata["path"],
            "media_type": media_type,
            "sha256": metadata["sha256"],
            "size": metadata["size"],
            "created_at": utc_now(),
        }
        self._persist_artifact_metadata(run_id, durable_metadata)
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND artifact_id=?", (run_id, artifact_id)
            ).fetchone()
            if existing is not None:
                if {key: existing[key] for key in expected} != expected:
                    raise IdempotencyConflict(
                        f"artifact {artifact_id} already exists with different bytes or metadata"
                    )
                return {
                    "artifact_id": artifact_id,
                    "uri": f"research://runs/{run_id}/artifacts/{artifact_id}",
                    "path": existing["relative_path"],
                    "media_type": existing["media_type"],
                    "sha256": existing["sha256"],
                    "size": existing["size"],
                }
            connection.execute(
                "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                (
                    run_id,
                    artifact_id,
                    metadata["path"],
                    media_type,
                    metadata["sha256"],
                    metadata["size"],
                    durable_metadata["created_at"],
                ),
            )
            self._outbox(connection, run_id, "ARTIFACT_ADDED", {"artifact_id": artifact_id})
        return {"artifact_id": artifact_id, "uri": f"research://runs/{run_id}/artifacts/{artifact_id}", **metadata, "media_type": media_type}

    def _persist_artifact_metadata(
        self, run_id: str, metadata: Mapping[str, Any]
    ) -> None:
        filename = _storage_name(str(metadata["artifact_id"]), "artifact")
        archive = self.archive(run_id)
        relative = f"runtime/artifact-index/{filename}"
        destination = archive._safe_relative(relative)
        with _ExclusiveFileLock(archive._lock_path):
            if archive.sealed:
                raise ArchiveError(f"run {run_id} is sealed")
            if destination.exists():
                existing = json.loads(destination.read_text(encoding="utf-8"))
                comparable_existing = {
                    key: value for key, value in existing.items() if key != "created_at"
                }
                comparable_new = {
                    key: value for key, value in metadata.items() if key != "created_at"
                }
                if comparable_existing != comparable_new:
                    raise IdempotencyConflict(
                        f"artifact {metadata['artifact_id']} metadata changed"
                    )
                return
            atomic_write(destination, canonical_json(metadata) + b"\n")

    def register_existing_artifact(
        self,
        run_id: str,
        artifact_id: str,
        relative_path: str,
        media_type: str,
        expected_sha256: str,
        expected_size: int | None = None,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        """Index controller-retained bytes in-place without copying or rewriting."""

        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            raise CatalogError("use index_external_archive for external bytes")
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("terminal artifact indexes are immutable")
        archive = self.archive(run_id)
        path = archive._safe_relative(relative_path)
        if not path.is_file() or archive._is_link_or_reparse(path):
            raise ArchiveError(f"artifact path is missing, non-regular, or linked: {relative_path}")
        content = path.read_bytes()
        actual_hash = sha256_bytes(content)
        if actual_hash != expected_sha256:
            raise ArchiveError(f"artifact hash mismatch for {relative_path}")
        if expected_size is not None and len(content) != expected_size:
            raise ArchiveError(f"artifact size mismatch for {relative_path}")
        metadata = {
            "run_id": run_id,
            "artifact_id": artifact_id,
            "relative_path": path.relative_to(archive.path).as_posix(),
            "media_type": media_type,
            "sha256": actual_hash,
            "size": len(content),
            "created_at": utc_now(),
        }
        self._persist_artifact_metadata(run_id, metadata)
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND artifact_id=?", (run_id, artifact_id)
            ).fetchone()
            if existing is not None:
                comparable = {key: existing[key] for key in ("relative_path", "media_type", "sha256", "size")}
                if comparable != {key: metadata[key] for key in comparable}:
                    raise IdempotencyConflict(
                        f"artifact {artifact_id} already points to different bytes"
                    )
                return {
                    **dict(existing),
                    "uri": f"research://runs/{run_id}/artifacts/{artifact_id}",
                }
            connection.execute(
                "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                tuple(metadata[key] for key in ("run_id", "artifact_id", "relative_path", "media_type", "sha256", "size", "created_at")),
            )
            self._outbox(connection, run_id, "ARTIFACT_REGISTERED", {"artifact_id": artifact_id})
        return {**metadata, "uri": f"research://runs/{run_id}/artifacts/{artifact_id}"}

    register_artifact = register_existing_artifact

    def archive_profile_selection(
        self,
        run_id: str,
        branch_id: str,
        attempt_id: str,
        snapshot: Mapping[str, Any],
        selection_reason: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        """Archive an exact specialist method snapshot and its selection receipt.

        The snapshot is reusable provenance; the receipt is the run-specific
        assertion that a particular physical attempt selected it. Both are
        first-class artifacts and therefore covered by the terminal seal.
        """

        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            raise CatalogError("external archives are read-only")
        if record.state in TERMINAL_RUN_STATES:
            raise CatalogError("cannot select a profile for a terminal run")
        if not isinstance(branch_id, str) or not branch_id.strip():
            raise CatalogError("branch_id is required for a profile selection")
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise CatalogError("attempt_id is required for a profile selection")
        if not isinstance(selection_reason, str) or not selection_reason.strip():
            raise CatalogError("profile selection_reason is required")
        normalized = validate_specialist_profile_snapshot(snapshot)
        profile_ref = {
            "profile_id": normalized["profile_id"],
            "version": normalized["version"],
            "content_sha256": normalized["content_sha256"],
            "selection_reason": selection_reason.strip(),
        }
        if normalized.get("human_review_required") is True:
            profile_ref["human_review_required"] = True
        snapshot_id = _profile_snapshot_artifact_id(
            normalized["profile_id"], normalized["version"]
        )
        snapshot_path = (
            "profiles/"
            + _storage_name(f"{normalized['profile_id']}\0{normalized['version']}", "snapshot")
        )
        snapshot_bytes = canonical_json(normalized) + b"\n"
        snapshot_artifact = self.add_artifact(
            run_id,
            snapshot_id,
            snapshot_bytes,
            "application/vnd.research-swarm.specialist-profile+json",
            owner_id,
            snapshot_path,
            client_id,
        )
        receipt = {
            "schema_version": "profile-selection-receipt.v1",
            "run_id": run_id,
            "branch_id": branch_id,
            "attempt_id": attempt_id,
            "profile_ref": profile_ref,
            "snapshot_artifact": {
                "artifact_id": snapshot_id,
                "uri": snapshot_artifact["uri"],
                "sha256": snapshot_artifact["sha256"],
            },
        }
        selection_id = _profile_selection_artifact_id(attempt_id)
        selection_path = f"runtime/profile-selections/{_storage_name(attempt_id, 'selection')}"
        selection_artifact = self.add_artifact(
            run_id,
            selection_id,
            canonical_json(receipt) + b"\n",
            "application/vnd.research-swarm.profile-selection-receipt+json",
            owner_id,
            selection_path,
            client_id,
        )
        event_payload = {
            "branch_id": branch_id,
            "attempt_id": attempt_id,
            "profile_ref": profile_ref,
            "snapshot_artifact_id": snapshot_id,
            "selection_artifact_id": selection_id,
        }
        event_id = "evt_profile_" + hashlib.sha256(
            f"{run_id}\0{attempt_id}".encode("utf-8")
        ).hexdigest()[:32]
        self.archive(run_id).append_event(
            "PROFILE_SELECTED", event_payload, event_id=event_id
        )
        with self._transaction() as connection:
            encoded_payload = _json(event_payload)
            exists = connection.execute(
                "SELECT 1 FROM outbox WHERE run_id=? AND event_type=? AND payload_json=? LIMIT 1",
                (run_id, "PROFILE_SELECTED", encoded_payload),
            ).fetchone()
            if exists is None:
                self._outbox(connection, run_id, "PROFILE_SELECTED", event_payload)
        return {
            "profile_ref": profile_ref,
            "snapshot_artifact": snapshot_artifact,
            "selection_artifact": selection_artifact,
        }

    def list_profile_selections(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> list[Mapping[str, Any]]:
        """Return durable selection receipts for run-receipt/contract audit refs."""

        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT artifact_id,relative_path,sha256,size FROM artifacts "
                "WHERE run_id=? AND media_type=? ORDER BY artifact_id",
                (
                    run_id,
                    "application/vnd.research-swarm.profile-selection-receipt+json",
                ),
            ).fetchall()
        receipts: list[Mapping[str, Any]] = []
        for row in rows:
            with self._connection() as connection:
                _, receipt = self._profile_artifact_json(
                    connection, run_id, row["artifact_id"]
                )
            receipt = dict(receipt)
            receipt["artifact_ref"] = {
                "artifact_id": row["artifact_id"],
                "uri": f"research://runs/{run_id}/artifacts/{row['artifact_id']}",
                "sha256": row["sha256"],
            }
            receipts.append(receipt)
        return receipts

    def sync_evidence(
        self,
        run_id: str,
        evidence: Sequence[Mapping[str, Any]],
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> int:
        for item in evidence:
            evidence_id = str(item.get("evidence_id") or item.get("claim_id") or "")
            text = item.get("text") or item.get("statement") or item.get("claim_text")
            if not evidence_id or not isinstance(text, str) or not text.strip():
                raise CatalogError("each evidence item requires evidence_id/claim_id and text")
            self.add_evidence(
                run_id,
                evidence_id,
                text,
                item.get("source_uri") or item.get("url"),
                item,
                owner_id,
                client_id,
            )
        return len(evidence)

    def list_artifacts(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> list[Mapping[str, Any]]:
        self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM artifacts WHERE run_id=? ORDER BY artifact_id", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def read_artifact(
        self,
        run_id: str,
        artifact_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        record = self.get_run(run_id, owner_id, client_id)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM artifacts WHERE run_id=? AND artifact_id=?", (run_id, artifact_id)
            ).fetchone()
        if row is None:
            raise CatalogError(f"unknown artifact {artifact_id}")
        if record.external_path:
            freshness = self.verify_external_archive(run_id, owner_id, client_id)
            if not freshness.valid:
                raise ArchiveError(
                    "external archive is stale; refusing artifact read: "
                    + "; ".join(freshness.errors)
                )
            external_root = Path(record.external_path).resolve()
            path = (external_root / row["relative_path"]).resolve()
            try:
                path.relative_to(external_root)
            except ValueError as exc:
                raise ArchiveError("external artifact path escapes the indexed archive") from exc
            cursor = path
            while cursor != external_root:
                if self._is_reparse(cursor):
                    raise ArchiveError("external artifact path contains a symlink/reparse point")
                cursor = cursor.parent
        else:
            path = self.archive(run_id)._safe_relative(row["relative_path"])
        content = path.read_bytes()
        if sha256_bytes(content) != row["sha256"]:
            raise ArchiveError(f"artifact {artifact_id} has drifted")
        return {**dict(row), "content": content}

    def rebuild_artifact_index(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> int:
        """Reconcile DB artifact rows from the archive's durable sidecar index."""

        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            raise CatalogError("external archives use their immutable external inventory")
        archive = self.archive(run_id)
        index_dir = archive.path / "runtime" / "artifact-index"
        if not index_dir.is_dir():
            return 0
        inserted = 0
        with self._transaction() as connection:
            for index_path in sorted(index_dir.glob("*.json")):
                if archive._is_link_or_reparse(index_path):
                    raise ArchiveError("artifact index contains a symlink/reparse point")
                item = json.loads(index_path.read_text(encoding="utf-8"))
                artifact_path = archive._safe_relative(item["relative_path"])
                if not artifact_path.is_file() or archive._is_link_or_reparse(artifact_path):
                    raise ArchiveError(
                        f"artifact index points to missing/unsafe bytes: {item['relative_path']}"
                    )
                content = artifact_path.read_bytes()
                if sha256_bytes(content) != item["sha256"] or len(content) != item["size"]:
                    raise ArchiveError(f"artifact index drift: {item['relative_path']}")
                changed = connection.execute(
                    "INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?,?,?,?)",
                    (
                        run_id,
                        item["artifact_id"],
                        item["relative_path"],
                        item["media_type"],
                        item["sha256"],
                        item["size"],
                        item.get("created_at", record.created_at),
                    ),
                ).rowcount
                inserted += changed
        return inserted

    def verify_run(
        self, run_id: str, owner_id: str | None = None, client_id: str | None = None
    ) -> VerificationResult:
        record = self.get_run(run_id, owner_id, client_id)
        if record.external_path:
            return self.verify_external_archive(run_id, owner_id, client_id)
        return self._verified_against_record(self.archive(run_id).verify(), record)

    @staticmethod
    def _recorded_seal_digest(record: RunRecord) -> str | None:
        """Trusted digest for comparison: catalog column, else result.seal.

        The column is write-once at sealing and cannot be rewritten by the
        archive. Native runs sealed before that column existed already stored
        the same digest on ``result.seal.seal_sha256``. A non-empty column
        always wins; the fallback only applies when the column is empty.
        """

        column = record.seal_sha256
        if isinstance(column, str) and column:
            return column
        result = record.result
        if not isinstance(result, Mapping):
            return None
        seal = result.get("seal")
        if not isinstance(seal, Mapping):
            return None
        digest = seal.get("seal_sha256")
        if isinstance(digest, str) and digest:
            return digest
        return None

    @staticmethod
    def _verified_against_record(
        verified: VerificationResult, record: RunRecord
    ) -> VerificationResult:
        """Compare the recomputed manifest digest with the one held at sealing.

        Runs with no digest in the catalog column and none on
        ``result.seal.seal_sha256`` have nothing to compare against. That is
        reported as unverifiable, not as a mismatch: absence of a recorded
        digest is not evidence of tampering.
        """

        recorded = Catalog._recorded_seal_digest(record)
        if not recorded:
            return replace(verified, seal_digest_state="UNRECORDED_LEGACY")
        if verified.seal_sha256 == recorded:
            return replace(verified, seal_digest_state="MATCHED")
        return replace(
            verified,
            valid=False,
            errors=(
                *verified.errors,
                "SEAL_DIGEST_MISMATCH: recomputed seal manifest digest "
                f"{verified.seal_sha256} does not match the digest recorded at "
                f"sealing time {recorded}",
            ),
            seal_digest_state="MISMATCH",
        )

    def pending_outbox(self, limit: int = 100) -> list[Mapping[str, Any]]:
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM outbox WHERE delivered_at IS NULL AND delivery_token IS NULL "
                "ORDER BY outbox_id LIMIT ?", (limit,)
            ).fetchall()
            token = secrets.token_urlsafe(24)
            ids = [row["outbox_id"] for row in rows]
            if ids:
                connection.executemany(
                    "UPDATE outbox SET delivery_token=? WHERE outbox_id=?", [(token, value) for value in ids]
                )
        return [{**dict(row), "payload": _decode(row["payload_json"]), "delivery_token": token} for row in rows]

    def complete_outbox(self, outbox_id: int, delivery_token: str) -> bool:
        with self._transaction() as connection:
            return connection.execute(
                "UPDATE outbox SET delivered_at=?,delivery_token=NULL WHERE outbox_id=? AND delivery_token=?",
                (utc_now(), outbox_id, delivery_token),
            ).rowcount == 1

    def _write_access_ledger(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute("SELECT * FROM access_events ORDER BY sequence").fetchall()
        content = b"".join(
            canonical_json(
                {
                    "schema_version": "access-event.v1",
                    "sequence": row["sequence"],
                    "run_id": row["run_id"],
                    "owner_id": row["owner_id"],
                    "previous_event_hash": row["previous_event_hash"],
                    "payload": _decode(row["payload_json"]),
                    "occurred_at": row["occurred_at"],
                    "event_hash": row["event_hash"],
                }
            )
            + b"\n"
            for row in rows
        )
        atomic_write(self.root / "access-events.jsonl", content)

    def _read_access_ledger(self) -> list[Mapping[str, Any]]:
        path = self.root / "access-events.jsonl"
        if not path.is_file():
            return []
        output: list[Mapping[str, Any]] = []
        previous_hash: str | None = None
        for line_number, raw in enumerate(path.read_bytes().splitlines(), start=1):
            try:
                event = json.loads(raw)
                claimed = event.pop("event_hash")
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise CatalogError(f"access event {line_number} is malformed: {exc}") from exc
            if event.get("sequence") != line_number:
                raise CatalogError(f"access event {line_number} sequence mismatch")
            if event.get("previous_event_hash") != previous_hash:
                raise CatalogError(f"access event {line_number} previous hash mismatch")
            if sha256_bytes(canonical_json(event)) != claimed:
                raise CatalogError(f"access event {line_number} hash mismatch")
            output.append({**event, "event_hash": claimed})
            previous_hash = claimed
        return output

    def _reconcile_access_ledger(self) -> None:
        events = self._read_access_ledger()
        if not events:
            return
        with self._transaction() as connection:
            for event in events:
                connection.execute(
                    "INSERT OR IGNORE INTO access_events VALUES(?,?,?,?,?,?,?)",
                    (
                        event["sequence"],
                        event["run_id"],
                        event["owner_id"],
                        event["previous_event_hash"],
                        _json(event["payload"]),
                        event["event_hash"],
                        event["occurred_at"],
                    ),
                )
                current = event.get("payload", {}).get("current")
                if current in {Visibility.SHARED.value, Visibility.PRIVATE.value}:
                    connection.execute(
                        "UPDATE runs SET visibility=?,updated_at=? WHERE run_id=? AND owner_id=?",
                        (current, event["occurred_at"], event["run_id"], event["owner_id"]),
                    )

    def _append_access_event(
        self, run_id: str, owner_id: str, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        lock_path = self.root / ".access-events.lock"
        with _ExclusiveFileLock(lock_path):
            with self._transaction() as connection:
                event_key = payload.get("idempotency_key")
                if event_key:
                    for existing in connection.execute(
                        "SELECT * FROM access_events WHERE run_id=? AND owner_id=? ORDER BY sequence",
                        (run_id, owner_id),
                    ).fetchall():
                        existing_payload = _decode(existing["payload_json"])
                        if existing_payload.get("idempotency_key") == event_key:
                            if existing_payload != dict(payload):
                                raise IdempotencyConflict(
                                    "access-event idempotency key has a different payload"
                                )
                            return {
                                "schema_version": "access-event.v1",
                                "sequence": existing["sequence"],
                                "run_id": run_id,
                                "owner_id": owner_id,
                                "previous_event_hash": existing["previous_event_hash"],
                                "payload": existing_payload,
                                "occurred_at": existing["occurred_at"],
                                "event_hash": existing["event_hash"],
                            }
                previous = connection.execute(
                    "SELECT sequence,event_hash FROM access_events ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                sequence = 1 if previous is None else int(previous["sequence"]) + 1
                previous_hash = None if previous is None else previous["event_hash"]
                occurred_at = utc_now()
                unsigned = {
                    "schema_version": "access-event.v1",
                    "sequence": sequence,
                    "run_id": run_id,
                    "owner_id": owner_id,
                    "previous_event_hash": previous_hash,
                    "payload": dict(payload),
                    "occurred_at": occurred_at,
                }
                event_hash = sha256_bytes(canonical_json(unsigned))
                connection.execute(
                    "INSERT INTO access_events VALUES(?,?,?,?,?,?,?)",
                    (
                        sequence,
                        run_id,
                        owner_id,
                        previous_hash,
                        _json(payload),
                        event_hash,
                        occurred_at,
                    ),
                )
                current_visibility = payload.get("current")
                if current_visibility in {Visibility.SHARED.value, Visibility.PRIVATE.value}:
                    connection.execute(
                        "UPDATE runs SET visibility=?,updated_at=? WHERE run_id=? AND owner_id=?",
                        (current_visibility, occurred_at, run_id, owner_id),
                    )
                self._write_access_ledger(connection)
                return {**unsigned, "event_hash": event_hash}

    def set_visibility(
        self,
        run_id: str,
        owner_id: str,
        client_id: str,
        visibility: Visibility | str,
        idempotency_key: str,
    ) -> RunRecord:
        target = Visibility(str(visibility))
        payload = {"run_id": run_id, "visibility": target.value}
        previous_record = self.get_run(run_id, owner_id, client_id)
        reservation = self.reserve_mutation(owner_id, "set_visibility", idempotency_key, payload)
        if reservation.is_replay:
            return self.get_run(run_id, owner_id, client_id)
        try:
            self._append_access_event(
                run_id,
                owner_id,
                {
                    "client_id": client_id,
                    "previous": previous_record.visibility.value,
                    "current": target.value,
                    "idempotency_key": idempotency_key,
                },
            )
            with self._transaction() as connection:
                row = self._row(connection, run_id, owner_id, client_id)
                self._outbox(
                    connection,
                    run_id,
                    "VISIBILITY_CHANGED",
                    {"previous": previous_record.visibility.value, "current": target.value},
                )
            self.complete_mutation(reservation, {"run_id": run_id, "visibility": target.value})
            return self.get_run(run_id, owner_id, client_id)
        except Exception as exc:
            self.fail_mutation(reservation, str(exc))
            raise

    def verify_access_ledger(self) -> VerificationResult:
        path = self.root / "access-events.jsonl"
        errors: list[str] = []
        previous_hash: str | None = None
        count = 0
        if not path.is_file():
            return VerificationResult("access-catalog", True, False, (), 0, None)
        for count, raw in enumerate(path.read_bytes().splitlines(), start=1):
            try:
                event = json.loads(raw)
                claimed = event.pop("event_hash")
                if event.get("sequence") != count:
                    errors.append(f"access event {count} sequence mismatch")
                if event.get("previous_event_hash") != previous_hash:
                    errors.append(f"access event {count} previous hash mismatch")
                if sha256_bytes(canonical_json(event)) != claimed:
                    errors.append(f"access event {count} hash mismatch")
                previous_hash = claimed
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                errors.append(f"access event {count} malformed: {exc}")
        return VerificationResult("access-catalog", not errors, False, tuple(errors), count, previous_hash)

    @staticmethod
    def _uncalibrated_capacity(reason: str = "no valid capacity profile") -> Mapping[str, Any]:
        return {
            "schema_version": "capacity-profile.v1",
            "status": "uncalibrated",
            "reason": reason,
            "levels": [],
            "chosen_max_concurrency": 1,
            "profile_sha256": None,
        }

    def capacity_profile(self) -> Mapping[str, Any]:
        path = self.root / "capacity-profile.v1.json"
        if not path.is_file():
            return self._uncalibrated_capacity()
        value = json.loads(path.read_text(encoding="utf-8"))
        claimed = value.pop("profile_sha256", None)
        actual = sha256_bytes(canonical_json(value))
        if claimed != actual:
            raise CatalogError("capacity profile hash mismatch")
        self._validate_capacity_profile(value, require_complete=True)
        self._verify_capacity_evidence(value)
        value["profile_sha256"] = claimed
        return value

    @staticmethod
    def _validate_capacity_profile(profile: Mapping[str, Any], require_complete: bool) -> None:
        levels = profile.get("levels")
        if not isinstance(levels, list) or [
            item.get("concurrency") for item in levels if isinstance(item, Mapping)
        ] != list(_CAPACITY_LEVELS):
            raise CatalogError("capacity profile must record benchmark levels 1,2,4,8 in order")
        required_top = {
            "schema_version",
            "status",
            "provider",
            "requested_model",
            "resolved_model",
            "observed_backend_model",
            "benchmarked_at",
            "benchmark_id",
            "benchmark_pack",
            "workloads_sha256",
            "config_sha256",
            "levels",
            "chosen_max_concurrency",
        }
        if set(profile) != required_top:
            raise CatalogError(
                "capacity profile requires exactly: " + ", ".join(sorted(required_top))
            )
        if profile.get("schema_version") != "capacity-profile.v1":
            raise CatalogError("invalid capacity profile schema_version")
        if profile.get("status") not in {"CALIBRATED", "uncalibrated"}:
            raise CatalogError("invalid capacity profile status")
        if profile.get("provider") != _CAPACITY_PROVIDER:
            raise CatalogError("capacity profile provider mismatch")
        if profile.get("requested_model") != _CAPACITY_REQUESTED_MODEL:
            raise CatalogError("capacity profile requested model mismatch")
        if profile.get("resolved_model") != _CAPACITY_RESOLVED_MODEL:
            raise CatalogError("capacity profile resolved model mismatch")
        if profile.get("observed_backend_model") != _CAPACITY_BACKEND_MODEL:
            raise CatalogError("capacity profile observed backend model mismatch")
        try:
            datetime.fromisoformat(str(profile["benchmarked_at"]).replace("Z", "+00:00"))
        except ValueError as exc:
            raise CatalogError("capacity profile benchmarked_at is invalid") from exc
        for name in ("benchmark_id", "workloads_sha256", "config_sha256"):
            if not isinstance(profile.get(name), str) or not str(profile[name]).strip():
                raise CatalogError(f"capacity profile {name} is required")
        for name in ("workloads_sha256", "config_sha256"):
            digest = str(profile[name])
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise CatalogError(f"capacity profile {name} is not a SHA-256")
        pack = profile.get("benchmark_pack")
        if not isinstance(pack, Mapping) or set(pack) != {
            "pack_id",
            "version",
            "content_sha256",
            "artifact",
        }:
            raise CatalogError("capacity profile benchmark_pack has an invalid shape")
        if not all(
            isinstance(pack.get(name), str) and str(pack[name]).strip()
            for name in ("pack_id", "version", "content_sha256")
        ):
            raise CatalogError("capacity profile benchmark_pack identity is invalid")
        content_hash = str(pack["content_sha256"])
        if len(content_hash) != 64 or any(
            char not in "0123456789abcdef" for char in content_hash
        ):
            raise CatalogError("capacity profile benchmark pack hash is invalid")

        green_prefix: list[int] = []
        prefix_open = True
        first_failed = False
        for item in levels:
            required = {
                "concurrency",
                "status",
                "errors",
                "rate_limits",
                "trace_integrity",
                "latency_ms",
                "evidence",
            }
            if not isinstance(item, Mapping) or set(item) != required:
                raise CatalogError(
                    "each capacity level requires status/errors/rate_limits/trace_integrity/latency/evidence"
                )
            if item["status"] not in {"PASS", "FAIL", "NOT_RUN"}:
                raise CatalogError("invalid capacity level status")
            if not isinstance(item["errors"], int) or item["errors"] < 0:
                raise CatalogError("capacity level errors must be a non-negative integer")
            if not isinstance(item["rate_limits"], int) or item["rate_limits"] < 0:
                raise CatalogError("capacity level rate_limits must be a non-negative integer")
            if not isinstance(item["trace_integrity"], bool):
                raise CatalogError("capacity level trace_integrity must be boolean")
            latency = item["latency_ms"]
            if latency is not None:
                if not isinstance(latency, Mapping) or set(latency) != {
                    "samples",
                    "min",
                    "p50",
                    "p95",
                    "max",
                }:
                    raise CatalogError("capacity level latency_ms has an invalid shape")
                if not isinstance(latency["samples"], int) or latency["samples"] < 1:
                    raise CatalogError("capacity latency sample count is invalid")
                if any(
                    not isinstance(latency[name], (int, float)) or latency[name] < 0
                    for name in ("min", "p50", "p95", "max")
                ):
                    raise CatalogError("capacity latency values must be non-negative numbers")
                if not latency["min"] <= latency["p50"] <= latency["p95"] <= latency["max"]:
                    raise CatalogError("capacity latency percentiles are not monotonic")
            evidence = item["evidence"]
            if not isinstance(evidence, Mapping) or set(evidence) != {"path", "sha256", "size"}:
                raise CatalogError("capacity level evidence has an invalid shape")
            green = (
                item["status"] == "PASS"
                and item["errors"] == 0
                and item["rate_limits"] == 0
                and item["trace_integrity"]
                and latency is not None
            )
            if prefix_open and green:
                green_prefix.append(int(item["concurrency"]))
            else:
                if first_failed and item["status"] != "NOT_RUN":
                    raise CatalogError(
                        "capacity levels above the first failure must be NOT_RUN"
                    )
                prefix_open = False
                if item["status"] == "PASS":
                    raise CatalogError("capacity levels cannot pass after the first failed level")
                if not first_failed:
                    if item["status"] != "FAIL":
                        raise CatalogError("the first non-green capacity level must be FAIL")
                    first_failed = True
            if item["status"] == "NOT_RUN" and latency is not None:
                raise CatalogError("a NOT_RUN capacity level cannot report latency")
        expected = max(green_prefix, default=1)
        if profile.get("chosen_max_concurrency") != expected:
            raise CatalogError(
                f"chosen_max_concurrency must be the highest consecutive green level ({expected})"
            )
        if profile["status"] == "CALIBRATED" and not green_prefix:
            raise CatalogError("CALIBRATED capacity requires a green level 1")
        if profile["status"] == "uncalibrated" and green_prefix:
            raise CatalogError("uncalibrated capacity cannot contain a green level 1")

    def _verify_capacity_evidence(self, profile: Mapping[str, Any]) -> None:
        references = [profile["benchmark_pack"]["artifact"]] + [
            item["evidence"] for item in profile["levels"]
        ]
        root = self.root.resolve()
        v2 = False
        for reference in references:
            if not isinstance(reference, Mapping) or set(reference) != {"path", "sha256", "size"}:
                raise CatalogError("capacity evidence reference has an invalid shape")
            try:
                path = (root / str(reference["path"])).resolve()
                path.relative_to(root)
            except ValueError as exc:
                raise CatalogError("capacity evidence path escapes the archive root") from exc
            cursor = path
            while cursor != root:
                if cursor.exists() and self._is_reparse(cursor):
                    raise CatalogError("capacity evidence path contains a symlink/reparse point")
                cursor = cursor.parent
            if not path.is_file():
                raise CatalogError(f"capacity evidence is missing: {reference['path']}")
            content = path.read_bytes()
            if sha256_bytes(content) != reference["sha256"] or len(content) != reference["size"]:
                raise CatalogError(f"capacity evidence drift: {reference['path']}")
            if reference == profile["benchmark_pack"]["artifact"]:
                try:
                    pack = json.loads(content)
                except (ValueError, UnicodeError):
                    continue  # Historical opaque evidence retains its original scope.
                config = pack.get("config") if isinstance(pack, Mapping) else None
                v2 = isinstance(config, Mapping) and config.get("tool_contract") == _CAPACITY_TOOL_CONTRACT_V2
                if v2:
                    validate_capacity_benchmark_pack(pack)
                    if (sha256_bytes(canonical_json(pack["config"])) != profile["config_sha256"]
                        or sha256_bytes(canonical_json(pack["workloads"])) != profile["workloads_sha256"]):
                        raise CatalogError("v2 capacity pack differs from the profile binding")
            elif v2 and any(level["status"] == "PASS" and reference == level["evidence"] for level in profile["levels"]):
                evidence = json.loads(content)
                receipts = (evidence.get("runner_result") or {}).get("receipts", [])
                for receipt in receipts:
                    if _capacity_v2_evidence_errors(receipt):
                        raise CatalogError("v2 capacity tool evidence is incomplete")
                    references.append(receipt["capacity_tool_evidence"]["native_trace"])
                    references.extend({key: capture[key] for key in ("path", "sha256", "size")}
                                      for capture in receipt["capacity_tool_evidence"]["web_captures"])

    def _write_capacity_profile(
        self, profile: Mapping[str, Any], *, allow_uncalibrated: bool
    ) -> Mapping[str, Any]:
        body = dict(profile)
        body.pop("profile_sha256", None)
        body.setdefault("schema_version", "capacity-profile.v1")
        body.setdefault("status", "CALIBRATED")
        body.setdefault("benchmarked_at", utc_now())
        if body.get("status") != "CALIBRATED" and not (
            allow_uncalibrated and body.get("status") == "uncalibrated"
        ):
            raise CatalogError("saved capacity profile must be CALIBRATED")
        self._validate_capacity_profile(body, require_complete=True)
        self._verify_capacity_evidence(body)
        output = dict(body)
        output["profile_sha256"] = sha256_bytes(canonical_json(body))
        with _ExclusiveFileLock(self.root / ".capacity-profile.lock"):
            atomic_write(self.root / "capacity-profile.v1.json", canonical_json(output) + b"\n")
        return output

    def save_capacity_profile(self, profile: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._write_capacity_profile(profile, allow_uncalibrated=False)

    @staticmethod
    def _capacity_latency(samples: Sequence[int | float]) -> Mapping[str, Any] | None:
        if not samples:
            return None
        ordered = sorted(float(value) for value in samples)

        def percentile(fraction: float) -> float:
            index = max(0, min(len(ordered) - 1, int((len(ordered) * fraction) + 0.999999) - 1))
            return ordered[index]

        return {
            "samples": len(ordered),
            "min": ordered[0],
            "p50": percentile(0.50),
            "p95": percentile(0.95),
            "max": ordered[-1],
        }

    def _write_capacity_evidence(
        self, relative_path: str, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        root = self.root.resolve()
        path = (root / relative_path).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise CatalogError("capacity evidence path escapes root") from exc
        content = canonical_json(payload) + b"\n"
        atomic_write(path, content)
        return {
            "path": path.relative_to(root).as_posix(),
            "sha256": sha256_bytes(content),
            "size": len(content),
        }

    @staticmethod
    def _normalize_capacity_level(
        concurrency: int,
        result: Mapping[str, Any],
        config_sha256: str,
        workloads_sha256: str,
        tool_contract: Mapping[str, Any] | None = None,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        required = {
            "concurrency",
            "provider",
            "requested_model",
            "resolved_model",
            "observed_backend_model",
            "config_sha256",
            "workloads_sha256",
            "errors",
            "rate_limits",
            "trace_integrity",
            "latency_ms",
            "receipts",
            "traces",
        }
        validation_errors: list[str] = []
        if set(result) != required:
            validation_errors.append(
                "runner result fields differ from capacity-level-result.v1"
            )
        exact_values = {
            "concurrency": concurrency,
            "provider": _CAPACITY_PROVIDER,
            "requested_model": _CAPACITY_REQUESTED_MODEL,
            "resolved_model": _CAPACITY_RESOLVED_MODEL,
            "observed_backend_model": _CAPACITY_BACKEND_MODEL,
            "config_sha256": config_sha256,
            "workloads_sha256": workloads_sha256,
        }
        for field, expected in exact_values.items():
            if result.get(field) != expected:
                validation_errors.append(f"{field} drift/mismatch")

        reported_errors = result.get("errors")
        if not isinstance(reported_errors, list) or any(
            not isinstance(value, str) for value in reported_errors
        ):
            validation_errors.append("errors must be an array of strings")
            errors: list[str] = []
        else:
            errors = [value[:500] for value in reported_errors]
        rate_limits = result.get("rate_limits")
        if not isinstance(rate_limits, int) or isinstance(rate_limits, bool) or rate_limits < 0:
            validation_errors.append("rate_limits must be a non-negative integer")
            rate_limits = 0
        latency_values = result.get("latency_ms")
        if not isinstance(latency_values, list) or any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or value < 0
            for value in latency_values
        ):
            validation_errors.append("latency_ms must be an array of non-negative numbers")
            latency_values = []
        receipts = result.get("receipts")
        traces = result.get("traces")
        if not isinstance(receipts, list) or any(
            not isinstance(value, Mapping) for value in receipts
        ):
            validation_errors.append("receipts must be an array of objects")
            receipts = []
        if not isinstance(traces, list) or any(not isinstance(value, Mapping) for value in traces):
            validation_errors.append("traces must be an array of objects")
            traces = []

        receipt_sessions: list[str] = []
        for receipt in receipts:
            session_id = receipt.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                validation_errors.append("each receipt requires session_id")
                continue
            receipt_sessions.append(session_id)
            for field, expected in {
                "provider": _CAPACITY_PROVIDER,
                "requested_model": _CAPACITY_REQUESTED_MODEL,
                "resolved_model": _CAPACITY_RESOLVED_MODEL,
                "observed_backend_model": _CAPACITY_BACKEND_MODEL,
            }.items():
                if receipt.get(field) != expected:
                    validation_errors.append(f"receipt {session_id} {field} mismatch")
            if "tool_names" in receipt and set(receipt["tool_names"]) - set(capacity_tool_contract(tool_contract)["allowed_tools"]):
                validation_errors.append(f"receipt {session_id} exceeds selected tool contract")
            if tool_contract == _CAPACITY_TOOL_CONTRACT_V2:
                validation_errors.extend(_capacity_v2_evidence_errors(receipt))
        trace_sessions: list[str] = []
        derived_trace_integrity = True
        for trace in traces:
            session_id = trace.get("session_id")
            digest = trace.get("sha256")
            if not isinstance(session_id, str) or not session_id:
                validation_errors.append("each trace requires session_id")
                derived_trace_integrity = False
                continue
            trace_sessions.append(session_id)
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or trace.get("integrity_valid") is not True
            ):
                derived_trace_integrity = False
                validation_errors.append(f"trace {session_id} failed integrity metadata")
        if len(receipt_sessions) != len(set(receipt_sessions)):
            validation_errors.append("receipt session_ids are not unique")
        if len(trace_sessions) != len(set(trace_sessions)):
            validation_errors.append("trace session_ids are not unique")
        if set(receipt_sessions) != set(trace_sessions):
            validation_errors.append("receipt/trace session sets differ")
            derived_trace_integrity = False
        if len(receipt_sessions) < concurrency or len(trace_sessions) < concurrency:
            validation_errors.append("insufficient physical sessions for requested concurrency")
            derived_trace_integrity = False
        reported_trace_integrity = result.get("trace_integrity")
        if not isinstance(reported_trace_integrity, bool):
            validation_errors.append("trace_integrity must be boolean")
            reported_trace_integrity = False
        trace_integrity = bool(reported_trace_integrity and derived_trace_integrity)
        if reported_trace_integrity != derived_trace_integrity:
            validation_errors.append("reported trace_integrity disagrees with retained traces")
        if len(latency_values) < concurrency:
            validation_errors.append("insufficient latency samples for requested concurrency")

        error_count = len(errors) + len(validation_errors)
        status = (
            "PASS"
            if error_count == 0 and rate_limits == 0 and trace_integrity
            else "FAIL"
        )
        evidence_payload = {
            "schema_version": "capacity-level-evidence.v1",
            "concurrency": concurrency,
            "runner_result": dict(result),
            "validation_errors": validation_errors,
        }
        summary = {
            "concurrency": concurrency,
            "status": status,
            "errors": error_count,
            "rate_limits": int(rate_limits),
            "trace_integrity": trace_integrity,
            "latency_ms": Catalog._capacity_latency(latency_values),
        }
        return summary, evidence_payload

    def benchmark_capacity(
        self,
        benchmark_pack: Mapping[str, Any],
        runner: Callable[[int, Mapping[str, Any]], Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        """Execute the sealed 1→2→4→8 benchmark through an injected live runner.

        The catalog owns ordering and disposition. The runner cannot choose or
        skip levels, and a failed level prevents every higher invocation. Raw
        receipts and trace metadata returned by the runner are retained in the
        evidence file referenced by the signed profile.
        """

        if not callable(runner):
            raise CatalogError("LIVE_RUNNER_NOT_CONFIGURED")
        pack = validate_capacity_benchmark_pack(benchmark_pack)
        workloads_sha256 = sha256_bytes(canonical_json(pack["workloads"]))
        config_sha256 = sha256_bytes(canonical_json(pack["config"]))
        benchmark_id = _ulid("cb")
        benchmark_root = f"capacity-benchmarks/{benchmark_id}"
        benchmarked_at = utc_now()
        with _ExclusiveFileLock(self.root / ".capacity-benchmark.lock", timeout=1.0):
            pack_artifact = self._write_capacity_evidence(
                f"{benchmark_root}/benchmark-pack.v1.json", pack
            )
            levels: list[Mapping[str, Any]] = []
            prefix_open = True
            for concurrency in _CAPACITY_LEVELS:
                if not prefix_open:
                    evidence = self._write_capacity_evidence(
                        f"{benchmark_root}/level-{concurrency}.v1.json",
                        {
                            "schema_version": "capacity-level-evidence.v1",
                            "concurrency": concurrency,
                            "runner_result": None,
                            "validation_errors": ["not run because a lower level failed"],
                        },
                    )
                    levels.append(
                        {
                            "concurrency": concurrency,
                            "status": "NOT_RUN",
                            "errors": 0,
                            "rate_limits": 0,
                            "trace_integrity": False,
                            "latency_ms": None,
                            "evidence": evidence,
                        }
                    )
                    continue
                try:
                    raw_result = runner(concurrency, json.loads(canonical_json(pack)))
                    if not isinstance(raw_result, Mapping):
                        raise CatalogError("capacity runner result must be an object")
                    result = json.loads(canonical_json(raw_result))
                    summary, evidence_payload = self._normalize_capacity_level(
                        concurrency, result, config_sha256, workloads_sha256, pack["config"]["tool_contract"]
                    )
                except Exception as exc:
                    message = f"{type(exc).__name__}: {str(exc)[:500]}"
                    summary = {
                        "concurrency": concurrency,
                        "status": "FAIL",
                        "errors": 1,
                        "rate_limits": 0,
                        "trace_integrity": False,
                        "latency_ms": None,
                    }
                    evidence_payload = {
                        "schema_version": "capacity-level-evidence.v1",
                        "concurrency": concurrency,
                        "runner_result": None,
                        "validation_errors": [message],
                    }
                evidence = self._write_capacity_evidence(
                    f"{benchmark_root}/level-{concurrency}.v1.json", evidence_payload
                )
                level = {**summary, "evidence": evidence}
                levels.append(level)
                prefix_open = level["status"] == "PASS"

            green_prefix: list[int] = []
            for level in levels:
                if level["status"] != "PASS":
                    break
                green_prefix.append(int(level["concurrency"]))
            body = {
                "schema_version": "capacity-profile.v1",
                "status": "CALIBRATED" if green_prefix else "uncalibrated",
                "provider": _CAPACITY_PROVIDER,
                "requested_model": _CAPACITY_REQUESTED_MODEL,
                "resolved_model": _CAPACITY_RESOLVED_MODEL,
                "observed_backend_model": _CAPACITY_BACKEND_MODEL,
                "benchmarked_at": benchmarked_at,
                "benchmark_id": benchmark_id,
                "benchmark_pack": {
                    "pack_id": pack["pack_id"],
                    "version": pack["version"],
                    "content_sha256": pack["pack_sha256"],
                    "artifact": pack_artifact,
                },
                "workloads_sha256": workloads_sha256,
                "config_sha256": config_sha256,
                "levels": levels,
                "chosen_max_concurrency": max(green_prefix, default=1),
            }
            return self._write_capacity_profile(body, allow_uncalibrated=True)

    @staticmethod
    def _is_reparse(path: Path) -> bool:
        info = path.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        return path.is_symlink() or bool(
            attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        )

    @classmethod
    def _external_inventory(
        cls, path: Path, sensitivity_manifest: Mapping[str, str]
    ) -> tuple[list[Mapping[str, Any]], str, int]:
        if cls._is_reparse(path):
            raise CatalogError("external archive root cannot be a symlink/reparse point")
        files: list[Mapping[str, Any]] = []
        for directory, names, filenames in os.walk(path, topdown=True, followlinks=False):
            directory_path = Path(directory)
            for name in list(names):
                candidate = directory_path / name
                if cls._is_reparse(candidate):
                    raise CatalogError(f"external archive contains a symlink/reparse point: {candidate}")
            for name in filenames:
                candidate = directory_path / name
                if cls._is_reparse(candidate) or not candidate.is_file():
                    raise CatalogError(f"external archive contains an unsafe file: {candidate}")
                relative = candidate.relative_to(path).as_posix()
                classification = sensitivity_manifest.get(relative)
                if classification not in _CLASSIFICATIONS:
                    raise CatalogError(f"missing or invalid sensitivity classification for {relative}")
                digest = hashlib.sha256()
                size = 0
                with candidate.open("rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
                files.append({"path": relative, "size": size, "sha256": digest.hexdigest(), "classification": classification})
        extra = set(sensitivity_manifest) - {entry["path"] for entry in files}
        if extra:
            raise CatalogError(f"sensitivity manifest names absent files: {sorted(extra)}")
        files.sort(key=lambda entry: entry["path"])
        tree_hash = sha256_bytes(canonical_json(files))
        return files, tree_hash, sum(entry["size"] for entry in files)

    def index_external_archive(
        self,
        path: str | os.PathLike[str],
        owner_id: str,
        client_id: str,
        idempotency_key: str,
        sensitivity_manifest: Mapping[str, str],
        allowed_roots: Sequence[str | os.PathLike[str]],
    ) -> RunRecord:
        target = Path(path).expanduser().resolve()
        roots = [Path(value).expanduser().resolve() for value in allowed_roots]
        if not roots:
            raise CatalogError("external indexing requires at least one explicitly allowed root")
        if not target.is_dir() or not any(target == root or target.is_relative_to(root) for root in roots):
            raise AccessDeniedError("external archive is outside explicitly allowed roots")
        payload = {"path": str(target), "sensitivity_manifest": dict(sensitivity_manifest)}
        reservation = self.reserve_mutation(owner_id, "index_external_archive", idempotency_key, payload)
        if reservation.is_replay:
            if reservation.status != "COMPLETE":
                raise CatalogError(f"external indexing is {reservation.status.lower()}")
            return self.get_run(str(reservation.result["run_id"]), owner_id, client_id)
        try:
            files, tree_hash, total_bytes = self._external_inventory(target, sensitivity_manifest)
            run_id = _ulid("rs_ext")
            now = utc_now()
            request = {
                "schema_version": "external-archive-index.v1",
                "path": str(target),
                "sensitivity_manifest": dict(sensitivity_manifest),
                "file_count": len(files),
                "total_bytes": total_bytes,
                "tree_sha256": tree_hash,
            }
            result = {"inventory": files, "tree_sha256": tree_hash}
            with self._transaction() as connection:
                connection.execute(
                    "INSERT INTO runs(run_id,owner_id,client_id,visibility,state,request_json,archive_uri,"
                    "result_json,created_at,updated_at,external_path,external_tree_hash,external_file_count,external_total_bytes) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        owner_id,
                        client_id,
                        Visibility.PRIVATE.value,
                        RunState.COMPLETED.value,
                        _json(request),
                        f"research://runs/{run_id}",
                        _json(result),
                        now,
                        now,
                        str(target),
                        tree_hash,
                        len(files),
                        total_bytes,
                    ),
                )
                for index, entry in enumerate(files, start=1):
                    connection.execute(
                        "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                        (run_id, f"external_{index:06d}", entry["path"], "application/octet-stream", entry["sha256"], entry["size"], now),
                    )
                self._outbox(connection, run_id, "EXTERNAL_ARCHIVE_INDEXED", {"tree_sha256": tree_hash})
            self.complete_mutation(reservation, {"run_id": run_id})
            return self.get_run(run_id, owner_id, client_id)
        except Exception as exc:
            self.fail_mutation(reservation, str(exc))
            raise

    def verify_external_archive(
        self,
        run_id: str,
        owner_id: str | None = None,
        client_id: str | None = None,
    ) -> VerificationResult:
        record = self.get_run(run_id, owner_id, client_id)
        if not record.external_path:
            raise CatalogError(f"run {run_id} is not an external archive")
        if record.state is RunState.STALE_EXTERNAL_ARCHIVE:
            return VerificationResult(
                run_id,
                False,
                True,
                ("external archive was previously marked stale",),
                0,
                record.external_tree_hash,
            )
        manifest = record.request.get("sensitivity_manifest")
        if not isinstance(manifest, Mapping):
            errors = ("external archive lacks a valid sensitivity manifest",)
            with self._transaction() as connection:
                connection.execute(
                    "UPDATE runs SET state=?,updated_at=? WHERE run_id=?",
                    (RunState.STALE_EXTERNAL_ARCHIVE.value, utc_now(), run_id),
                )
            return VerificationResult(run_id, False, True, errors, 0, record.external_tree_hash)
        errors: list[str] = []
        try:
            files, tree_hash, total_bytes = self._external_inventory(Path(record.external_path), manifest)
            if tree_hash != record.external_tree_hash:
                errors.append("external archive tree hash drift")
            if len(files) != record.request.get("file_count"):
                errors.append("external archive file count drift")
            if total_bytes != record.request.get("total_bytes"):
                errors.append("external archive byte count drift")
        except Exception as exc:
            files = []
            tree_hash = None
            errors.append(str(exc))
        if errors and record.state is not RunState.STALE_EXTERNAL_ARCHIVE:
            with self._transaction() as connection:
                connection.execute(
                    "UPDATE runs SET state=?,updated_at=? WHERE run_id=?",
                    (RunState.STALE_EXTERNAL_ARCHIVE.value, utc_now(), run_id),
                )
                self._outbox(connection, run_id, "EXTERNAL_ARCHIVE_STALE", {"errors": errors})
        return VerificationResult(run_id, not errors, True, tuple(errors), len(files), tree_hash)

    @classmethod
    def rebuild_from_archives(
        cls, root: str | os.PathLike[str] | None = None
    ) -> "Catalog":
        """Rebuild the operational SQLite index from native archive bytes.

        The caller must move/remove a corrupt database first.  Native archives
        are never modified. External indexes cannot be reconstructed because
        their canonical data remains outside ``runs/``; they must be reindexed.
        """

        catalog = cls(root)
        with catalog._connection() as connection:
            existing = connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        if existing:
            raise CatalogError("rebuild target catalog is not empty")
        visibility_overrides: dict[str, str] = {}
        access_events: list[Mapping[str, Any]] = []
        access_path = catalog.root / "access-events.jsonl"
        if access_path.is_file():
            previous_hash: str | None = None
            for line_number, raw in enumerate(access_path.read_bytes().splitlines(), start=1):
                event = json.loads(raw)
                claimed = event.pop("event_hash")
                if event.get("sequence") != line_number or event.get("previous_event_hash") != previous_hash:
                    raise CatalogError("cannot rebuild from a broken access-event chain")
                if sha256_bytes(canonical_json(event)) != claimed:
                    raise CatalogError("cannot rebuild from a tampered access-event chain")
                current = event.get("payload", {}).get("current")
                if current in {Visibility.SHARED.value, Visibility.PRIVATE.value}:
                    visibility_overrides[str(event["run_id"])] = str(current)
                access_events.append({**event, "event_hash": claimed})
                previous_hash = claimed

        if access_events:
            with catalog._transaction() as connection:
                for event in access_events:
                    connection.execute(
                        "INSERT OR IGNORE INTO access_events VALUES(?,?,?,?,?,?,?)",
                        (
                            event["sequence"],
                            event["run_id"],
                            event["owner_id"],
                            event["previous_event_hash"],
                            _json(event["payload"]),
                            event["event_hash"],
                            event["occurred_at"],
                        ),
                    )

        for run_path in sorted((catalog.root / "runs").iterdir()):
            if not run_path.is_dir() or RunArchive._is_link_or_reparse(run_path):
                continue
            run_id = run_path.name
            archive = catalog.archive(run_id)
            manifest_path = run_path / "manifest.v1.json"
            request_path = run_path / "request.v1.json"
            if not manifest_path.is_file() or not request_path.is_file():
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            request = json.loads(request_path.read_text(encoding="utf-8"))
            owner_id = manifest.get("owner_id")
            client_id = manifest.get("client_id")
            visibility = visibility_overrides.get(
                run_id,
                manifest.get("visibility_at_creation", request.get("visibility", "shared")),
            )
            if not owner_id or not client_id:
                raise CatalogError(f"archive {run_id} lacks reconstructible owner/client identity")
            checkpoint: Mapping[str, Any] = {}
            checkpoint_path = run_path / "runtime" / "checkpoint.v1.json"
            if checkpoint_path.is_file():
                checkpoint_envelope = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                checkpoint = checkpoint_envelope.get("checkpoint", {})
                if not isinstance(checkpoint, Mapping):
                    raise ArchiveError(f"archive {run_id} has an invalid controller checkpoint")

            input_requests = [
                validate_pending_input_request(item)
                for item in checkpoint.get("pending_input_requests", [])
            ]
            bindings_by_id = {
                binding.input_id: binding
                for item in checkpoint.get("input_bindings", [])
                for binding in (validate_research_input_binding(item),)
            }
            for input_path in sorted((run_path / "runtime" / "inputs").glob("*.json")):
                binding = validate_research_input_binding(
                    json.loads(input_path.read_text(encoding="utf-8"))
                )
                current = bindings_by_id.get(binding.input_id)
                rank = {"BOUND": 1, "CONSUMED": 2}
                if current is None or rank[str(binding.state)] > rank[str(current.state)]:
                    bindings_by_id[binding.input_id] = binding
                elif (
                    rank[str(binding.state)] == rank[str(current.state)]
                    and binding != current
                ):
                    raise ArchiveError(
                        f"archive {run_id} has conflicting input binding bytes"
                    )
            binding_by_request = {
                binding.request_id: binding for binding in bindings_by_id.values()
            }
            reconciled_requests: list[PendingInputRequest] = []
            for input_request in input_requests:
                binding = binding_by_request.get(input_request.request_id)
                if binding is None:
                    reconciled_requests.append(input_request)
                    continue
                reconciled_requests.append(
                    validate_pending_input_request(
                        replace(
                            input_request,
                            state=binding.state,
                            bound_input_id=binding.input_id,
                            bound_at=binding.supplied_at,
                            consumed_at=binding.consumed_at,
                            consumed_by_attempt_id=binding.consumed_by_attempt_id,
                        )
                    )
                )
            state = RunState.QUEUED
            result: Mapping[str, Any] | None = None
            result_path = run_path / "final" / "controller-result.v1.json"
            if result_path.is_file():
                result = json.loads(result_path.read_text(encoding="utf-8"))
            if archive.sealed:
                verification = archive.verify()
                if not verification.valid:
                    raise ArchiveError(f"cannot rebuild tampered archive {run_id}: {verification.errors}")
                state_text = result.get("state") if isinstance(result, Mapping) else None
                if state_text in {item.value for item in TERMINAL_RUN_STATES}:
                    state = RunState(str(state_text))
                else:
                    state = RunState.COMPLETED
            elif reconciled_requests:
                if any(str(item.state) == "OPEN" for item in reconciled_requests):
                    state = RunState.WAITING_FOR_INPUT
                elif any(str(item.state) == "BOUND" for item in reconciled_requests):
                    state = RunState.PAUSED
                else:
                    checkpoint_state = str(checkpoint.get("state", "RUNNING"))
                    state = (
                        RunState(checkpoint_state)
                        if checkpoint_state
                        in {
                            RunState.QUEUED.value,
                            RunState.RUNNING.value,
                            RunState.WAITING_FOR_INPUT.value,
                            RunState.PAUSED.value,
                        }
                        else RunState.RUNNING
                    )
            elif str(checkpoint.get("state", "")) in {
                RunState.QUEUED.value,
                RunState.RUNNING.value,
                RunState.WAITING_FOR_INPUT.value,
                RunState.PAUSED.value,
            }:
                state = RunState(str(checkpoint["state"]))
            created_at = manifest.get("created_at", utc_now())
            with catalog._transaction() as connection:
                connection.execute(
                    "INSERT INTO runs(run_id,owner_id,client_id,visibility,state,request_json,"
                    "continuation_of,archive_uri,result_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        owner_id,
                        client_id,
                        Visibility(str(visibility)).value,
                        state.value,
                        _json(request),
                        manifest.get("continuation_of"),
                        f"research://runs/{run_id}",
                        _json(result) if result is not None else None,
                        created_at,
                        created_at,
                    ),
                )
                for evidence_path in sorted((run_path / "runtime" / "evidence").glob("*.json")):
                    item = json.loads(evidence_path.read_text(encoding="utf-8"))
                    connection.execute(
                        "INSERT INTO evidence VALUES(?,?,?,?,?,?)",
                        (
                            run_id,
                            item["evidence_id"],
                            item["text"],
                            item.get("source_uri"),
                            _json(item["payload"]),
                            item["created_at"],
                        ),
                    )
                    connection.execute(
                        "INSERT INTO evidence_fts(run_id,evidence_id,text,source_uri) VALUES(?,?,?,?)",
                        (run_id, item["evidence_id"], item["text"], item.get("source_uri")),
                    )
                if checkpoint_path.is_file():
                    for item in checkpoint.get("branches", []):
                        branch = validate_evidence_branch(item)
                        connection.execute(
                            "INSERT INTO branches VALUES(?,?,?,?,?,?,?)",
                            (
                                run_id,
                                branch.branch_id,
                                _json(branch.to_dict()),
                                str(branch.status),
                                branch.idempotency_key,
                                branch.created_at or created_at,
                                branch.updated_at or created_at,
                            ),
                        )
                    for item in checkpoint.get("attempts", []):
                        attempt = validate_branch_attempt(item)
                        connection.execute(
                            "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)",
                            (
                                run_id,
                                attempt.attempt_id,
                                attempt.branch_id,
                                _json(attempt.to_dict()),
                                str(attempt.status),
                                attempt.idempotency_key,
                                attempt.started_at or created_at,
                                attempt.finished_at or created_at,
                            ),
                        )
                    catalog._sync_input_lifecycle(
                        connection,
                        run_id,
                        [item.to_dict() for item in reconciled_requests],
                        [item.to_dict() for item in bindings_by_id.values()],
                    )
                artifact_index = run_path / "runtime" / "artifact-index"
                index_files = sorted(artifact_index.glob("*.json")) if artifact_index.is_dir() else []
                for index_path in index_files:
                    item = json.loads(index_path.read_text(encoding="utf-8"))
                    file_path = archive._safe_relative(item["relative_path"])
                    if not file_path.is_file() or archive._is_link_or_reparse(file_path):
                        raise ArchiveError(
                            f"artifact index points to missing/unsafe bytes: {item['relative_path']}"
                        )
                    content = file_path.read_bytes()
                    if sha256_bytes(content) != item["sha256"] or len(content) != item["size"]:
                        raise ArchiveError(
                            f"artifact index hash/size mismatch: {item['relative_path']}"
                        )
                    connection.execute(
                        "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                        (
                            run_id,
                            item["artifact_id"],
                            item["relative_path"],
                            item["media_type"],
                            item["sha256"],
                            item["size"],
                            item.get("created_at", created_at),
                        ),
                    )
        return catalog
