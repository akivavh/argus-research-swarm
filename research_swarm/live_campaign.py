"""Administrative U3 campaign gate for real provider validation.

The public MCP surface never imports this module.  By default a local operator
authenticated to the Grok CLI may invoke the provider without an attempt token
(login is authorization).  Shared/server deployments opt in with
``RESEARCH_SWARM_REQUIRE_LIVE_TOKEN=1``, which requires the live-campaign
prepare → preflight → authorize path and a bound attempt token.  Campaign
stages still bind each physical attempt to a stage-scoped token when that flow
is used.  Earlier U1/U2 receipts are inputs, never mutations.
"""

from __future__ import annotations

import io
import json
import os
import re
import stat
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import MISSING, dataclass, fields
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator

from . import __version__
from .archive import (
    RunArchive,
    _ExclusiveFileLock,
    atomic_write,
    canonical_json,
    sha256_bytes,
    utc_now,
)
from .catalog import validate_capacity_benchmark_pack
from .intake import validate_research_request
from .verification import RuntimeFingerprint, runtime_fingerprint


CAMPAIGN_SCHEMA_VERSION = "live-campaign.v1"
ALIGNMENT_SCHEMA_VERSION = "live-campaign-alignment.v1"
AUTHORIZATION_SCHEMA_VERSION = "live-campaign-authorization.v1"
PREFLIGHT_SCHEMA_VERSION = "live-campaign-preflight.v1"
ATTEMPT_TOKEN_SCHEMA_VERSION = "live-campaign-attempt-token.v1"
STAGE_RECEIPT_SCHEMA_VERSION = "live-campaign-stage-receipt.v1"
STAGE_PROGRESSION_SCHEMA_VERSION = "live-campaign-stage-progression.v1"

SCHEMA_NAMES = (
    "live-campaign.v1.schema.json",
    "live-campaign-alignment.v1.schema.json",
    "live-campaign-authorization.v1.schema.json",
    "live-campaign-preflight.v1.schema.json",
    "live-campaign-attempt-token.v1.schema.json",
    "live-campaign-stage-receipt.v1.schema.json",
)
STAGE_ORDER = ("C0", "C1", "CAPACITY", "C2", "C3")
STAGE_KINDS = {
    "C0": "TRACE_PROBE",
    "C1": "RESEARCH_CANARY",
    "CAPACITY": "CAPACITY_BENCHMARK",
    "C2": "RESEARCH_CANARY",
    "C3": "PANEL_CANARY",
}
STAGE_DEPENDENCIES = {
    "C0": (),
    "C1": ("C0",),
    "CAPACITY": ("C1",),
    "C2": ("CAPACITY",),
    "C3": ("C2",),
}
TERMINAL_STAGE_STATUSES = frozenset({"PASS", "FAIL", "BLOCKED", "INCONCLUSIVE"})
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_ADMIN_BYTES = 16 * 1024 * 1024
_MAX_RUNTIME_WHEEL_BYTES = 128 * 1024 * 1024
_CONTROLLED_VALIDATION_SCHEMA = "u3-controlled-dry-run-validation.v1.schema.json"
_CONTROLLED_VALIDATION_VERSION = "u3-controlled-dry-run-validation.v1"
_CONTROLLED_VALIDATION_CLAIM = "U3_CONTROLLED_DRY_RUN_PASS"
_PROVIDER_ARTIFACT_NAMES = {
    "prompt": "prompt.md",
    "schema": "schema.json",
    "command": "command.json",
    "preflight": "preflight.json",
    "authorization": "authorization.json",
    "session_binding": "session-binding.json",
    "stdout": "stdout.json",
    "stderr": "stderr.txt",
    "terminal": "terminal.json",
    "trace": "trace.tar.gz",
    "receipt": "receipt.json",
}
_PROVIDER_GRANT_FIELDS = {
    "schema_version",
    "campaign_id",
    "authorization_sha256",
    "stage_id",
    "stage_attempt_id",
    "run_id",
    "attempt_id",
    "session_id",
    "requested_model",
    "tool_contract",
    "allowed_tools",
    "frozen_corpus_sha256",
    "frozen_corpus_payload_sha256",
    "issued_at",
    "grant_sha256",
}
_PROVIDER_AUTHORIZATION_FIELDS = {
    "campaign_id",
    "authorization_sha256",
    "stage_id",
    "run_id",
    "attempt_id",
    "session_id",
    "requested_model",
    "tool_contract",
    "allowed_tools",
    "frozen_corpus_sha256",
    "frozen_corpus_payload_sha256",
    "authorization_grant_path",
    "authorization_grant_sha256",
}
_PROVIDER_SESSION_BINDING_FIELDS = {
    "run_id",
    "attempt_id",
    "session_id",
    "resume",
    "tool_contract",
    "frozen_corpus_sha256",
    "frozen_corpus_payload_sha256",
}
_PROVIDER_AUTHORIZED_EVENT_FIELDS = {
    "stage_id",
    "stage_attempt_id",
    "run_id",
    "attempt_id",
    "session_id",
    "tool_contract",
    "frozen_corpus_sha256",
    "frozen_corpus_payload_sha256",
    "grant_sha256",
}


class LiveCampaignError(RuntimeError):
    """Stable, fail-closed error raised by the administrative campaign gate."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _unsigned_sha256(value: Mapping[str, Any], digest_field: str) -> str:
    body = deepcopy(dict(value))
    body.pop(digest_field, None)
    return sha256_bytes(canonical_json(body))


def live_campaign_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "campaign_sha256")


def alignment_sha256(value: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(value))


def authorization_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "authorization_sha256")


def preflight_receipt_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "receipt_sha256")


def attempt_token_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "token_sha256")


def stage_receipt_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "receipt_sha256")


def stage_sha256(value: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(value))


def stage_progression_sha256(value: Mapping[str, Any]) -> str:
    return _unsigned_sha256(value, "progression_sha256")


def _initial_authorized_stage_ids(
    active_alignment: Mapping[str, Any], *, controlled_rehearsal: bool
) -> list[str]:
    """Derive immutable prepare-time stage authority from the trusted pointer.

    The repository outcome pointer deliberately says that the only live step
    following preflight is C0.  A raw ``--execute-live`` for a later stage must
    therefore not inherit the full campaign envelope.  Direct versioned
    alignments remain useful for controlled fixtures and explicitly carry the
    complete stage list in their own authorization scope.
    """

    schema_version = active_alignment.get("schema_version")
    if schema_version == "outcome-alignment.v1":
        if active_alignment.get("allowed_next_state") != "PREFLIGHT_PASS_THEN_C0":
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_STAGE_FRONTIER_INVALID",
                "the active outcome pointer does not authorize initial C0 execution",
            )
        if active_alignment.get("stage_progression_gate") != {
            "initial_authorized_stage_ids": ["C0"],
            "later_stage_authority": "OWNER_BOUND_PROGRESSION_RECORD",
            "dependency_receipt_binding_required": True,
            "execute_flag_grants_no_authority_by_itself": True,
        }:
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_STAGE_FRONTIER_INVALID",
                "the active outcome pointer lacks the exact owner progression gate",
            )
        return ["C0"]
    if schema_version == ALIGNMENT_SCHEMA_VERSION:
        if not controlled_rehearsal:
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_OUTCOME_POINTER_REQUIRED",
                "production prepare cannot use the direct versioned alignment",
            )
        scope = active_alignment.get("authorization_scope")
        stage_ids = scope.get("stage_ids") if isinstance(scope, Mapping) else None
        if stage_ids != list(STAGE_ORDER):
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_STAGE_FRONTIER_INVALID",
                "the direct versioned alignment does not explicitly authorize the frozen stages",
            )
        return list(STAGE_ORDER)
    raise LiveCampaignError(
        "ACTIVE_ALIGNMENT_STAGE_FRONTIER_INVALID",
        "the active alignment cannot establish stage authority",
    )


def _is_reparse(path: Path) -> bool:
    try:
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return True
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _safe_existing_file(
    path: str | os.PathLike[str], *, label: str, maximum: int = _MAX_ADMIN_BYTES
) -> tuple[Path, bytes]:
    candidate = Path(path).expanduser()
    try:
        resolved = candidate.resolve(strict=True)
        if resolved.is_symlink() or _is_reparse(resolved) or not resolved.is_file():
            raise LiveCampaignError("UNSAFE_CAMPAIGN_ARTIFACT", f"{label} is redirected or not a file")
        before = resolved.stat()
        if before.st_size > maximum:
            raise LiveCampaignError("CAMPAIGN_ARTIFACT_TOO_LARGE", f"{label} exceeds {maximum} bytes")
        raw = resolved.read_bytes()
        after = resolved.stat()
    except LiveCampaignError:
        raise
    except OSError as exc:
        raise LiveCampaignError("CAMPAIGN_ARTIFACT_MISSING", f"cannot read {label}: {exc}") from exc
    if (
        before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or len(raw) != after.st_size
    ):
        raise LiveCampaignError("CAMPAIGN_ARTIFACT_CHANGED", f"{label} changed while read")
    return resolved, raw


def _json_object(raw: bytes, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LiveCampaignError("INVALID_CAMPAIGN_JSON", f"invalid {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise LiveCampaignError("INVALID_CAMPAIGN_JSON", f"{label} must be an object")
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise LiveCampaignError("INVALID_CAMPAIGN_JSON", f"{label} is not canonical JSON: {exc}") from exc


def _safe_relative_artifact_path(value: Any, *, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise LiveCampaignError("RUNTIME_RELEASE_INVALID", f"{label} is not a safe relative path")
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise LiveCampaignError("RUNTIME_RELEASE_INVALID", f"{label} is not a safe relative path")
    return pure


def _runtime_member_is_fingerprinted(path: PurePosixPath) -> bool:
    if not path.parts:
        return False
    if path.parts[0] == "research_swarm":
        return "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}
    if path.parts[0] == "schemas":
        return len(path.parts) == 2 and (
            path.name == "__init__.py" or path.name.endswith(".schema.json")
        )
    return path.as_posix() in {
        "scripts/__init__.py",
        "scripts/shared_research_contract.py",
    }


def _controlled_validation_schema() -> dict[str, Any]:
    path = Path(__file__).resolve().parent.parent / "schemas" / _CONTROLLED_VALIDATION_SCHEMA
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
        Draft202012Validator.check_schema(value)
    except Exception as exc:
        raise LiveCampaignError(
            "RUNTIME_RELEASE_SCHEMA_INVALID",
            f"invalid distributed {_CONTROLLED_VALIDATION_SCHEMA}: {exc}",
        ) from exc
    return value


def _runtime_release_from_receipt(
    receipt_path: str | os.PathLike[str],
    *,
    campaign: Mapping[str, Any],
) -> dict[str, Any]:
    """Read the sealed wheel from its controlled-validation receipt.

    This intentionally does not trust an operator-supplied wheel digest.  The
    receipt self-seal, exact wheel bytes, every source-owned wheel member, and
    the fingerprint implied by those members are checked as one unit.
    """

    receipt_source, receipt_raw = _safe_existing_file(
        receipt_path, label="controlled validation receipt"
    )
    receipt = _json_object(receipt_raw, label="controlled validation receipt")
    if receipt_raw != canonical_json(receipt) + b"\n":
        raise LiveCampaignError(
            "RUNTIME_RELEASE_RECEIPT_NOT_CANONICAL",
            "controlled validation receipt is not canonical JSON",
        )
    errors = sorted(
        Draft202012Validator(_controlled_validation_schema()).iter_errors(receipt),
        key=lambda item: list(item.path),
    )
    if errors:
        path = ".".join(str(part) for part in errors[0].path) or "$"
        raise LiveCampaignError(
            "RUNTIME_RELEASE_RECEIPT_INVALID",
            f"controlled validation receipt at {path}: {errors[0].message}",
        )
    if (
        receipt.get("schema_version") != _CONTROLLED_VALIDATION_VERSION
        or receipt.get("status") != "PASS"
        or receipt.get("claim") != _CONTROLLED_VALIDATION_CLAIM
        or receipt.get("receipt_sha256") != _unsigned_sha256(receipt, "receipt_sha256")
    ):
        raise LiveCampaignError(
            "RUNTIME_RELEASE_RECEIPT_INVALID",
            "controlled validation receipt status, claim, or self-seal is invalid",
        )
    execution = receipt.get("execution")
    if not isinstance(execution, Mapping) or {
        "campaign_id": execution.get("campaign_id"),
        "campaign_sha256": execution.get("campaign_sha256"),
        "campaign_verification_status": execution.get("campaign_verification_status"),
    } != {
        "campaign_id": campaign["campaign_id"],
        "campaign_sha256": campaign["campaign_sha256"],
        "campaign_verification_status": "PASS",
    }:
        raise LiveCampaignError(
            "RUNTIME_RELEASE_CAMPAIGN_MISMATCH",
            "controlled validation receipt belongs to another campaign",
        )

    wheel_ref = receipt.get("runtime_wheel")
    if not isinstance(wheel_ref, Mapping):
        raise LiveCampaignError("RUNTIME_RELEASE_INVALID", "runtime_wheel is missing")
    wheel_relative = _safe_relative_artifact_path(
        wheel_ref.get("path"), label="runtime wheel path"
    )
    try:
        wheel_candidate = receipt_source.parent.joinpath(*wheel_relative.parts).resolve(strict=True)
        wheel_candidate.relative_to(receipt_source.parent)
    except (OSError, ValueError) as exc:
        raise LiveCampaignError(
            "RUNTIME_RELEASE_INVALID", "runtime wheel escapes or is missing from the receipt bundle"
        ) from exc
    wheel_source, wheel_raw = _safe_existing_file(
        wheel_candidate,
        label="sealed runtime wheel",
        maximum=_MAX_RUNTIME_WHEEL_BYTES,
    )
    if (
        wheel_ref.get("sha256") != sha256_bytes(wheel_raw)
        or wheel_ref.get("size") != len(wheel_raw)
    ):
        raise LiveCampaignError(
            "RUNTIME_RELEASE_WHEEL_MISMATCH", "sealed wheel SHA-256 or byte size differs"
        )

    bound = wheel_ref.get("bound_members")
    if not isinstance(bound, list) or not bound:
        raise LiveCampaignError("RUNTIME_RELEASE_INVALID", "bound wheel members are missing")
    if wheel_ref.get("bound_member_tree_sha256") != sha256_bytes(canonical_json(bound)):
        raise LiveCampaignError(
            "RUNTIME_RELEASE_MEMBER_TREE_MISMATCH", "bound member tree seal differs"
        )
    member_paths: list[str] = []
    normalized_rows: list[dict[str, Any]] = []
    for index, row in enumerate(bound):
        if not isinstance(row, Mapping) or set(row) != {"path", "sha256", "size"}:
            raise LiveCampaignError(
                "RUNTIME_RELEASE_INVALID", f"bound member {index} is not an exact file reference"
            )
        pure = _safe_relative_artifact_path(row.get("path"), label=f"bound member {index}")
        if not _SHA256.fullmatch(str(row.get("sha256", ""))) or not isinstance(row.get("size"), int):
            raise LiveCampaignError(
                "RUNTIME_RELEASE_INVALID", f"bound member {index} has invalid hash or size"
            )
        member_paths.append(pure.as_posix())
        normalized_rows.append(dict(row))
    if member_paths != sorted(member_paths) or len(member_paths) != len(set(member_paths)):
        raise LiveCampaignError(
            "RUNTIME_RELEASE_INVALID", "bound wheel members must be unique and sorted"
        )

    try:
        with zipfile.ZipFile(io.BytesIO(wheel_raw)) as archive:
            archive_names = [name for name in archive.namelist() if not name.endswith("/")]
            if len(archive_names) != len(set(archive_names)):
                raise LiveCampaignError(
                    "RUNTIME_RELEASE_WHEEL_INVALID", "sealed wheel has duplicate members"
                )
            source_owned = sorted(
                name
                for name in archive_names
                if name.startswith(("research_swarm/", "schemas/", "scripts/"))
            )
            if source_owned != member_paths:
                raise LiveCampaignError(
                    "RUNTIME_RELEASE_MEMBER_SET_MISMATCH",
                    "receipt does not bind every source-owned wheel member",
                )
            for row in normalized_rows:
                raw = archive.read(row["path"])
                if len(raw) != row["size"] or sha256_bytes(raw) != row["sha256"]:
                    raise LiveCampaignError(
                        "RUNTIME_RELEASE_MEMBER_MISMATCH",
                        f"sealed wheel member differs: {row['path']}",
                    )
    except LiveCampaignError:
        raise
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        raise LiveCampaignError("RUNTIME_RELEASE_WHEEL_INVALID", str(exc)) from exc

    fingerprint_rows: list[bytes] = []
    fingerprint_size = 0
    fingerprint_count = 0
    for row in normalized_rows:
        pure = PurePosixPath(row["path"])
        if not _runtime_member_is_fingerprinted(pure):
            continue
        fingerprint_rows.append(
            f"{pure.as_posix()}\0{row['size']}\0{row['sha256']}".encode("utf-8")
        )
        fingerprint_count += 1
        fingerprint_size += row["size"]
    if not fingerprint_rows:
        raise LiveCampaignError("RUNTIME_RELEASE_INVALID", "wheel implies no runtime fingerprint")
    expected_fingerprint = RuntimeFingerprint(
        tree_sha256=sha256_bytes(b"\n".join(fingerprint_rows)),
        file_count=fingerprint_count,
        total_bytes=fingerprint_size,
    )
    return {
        "receipt": {
            "canonical_path": str(receipt_source),
            "sha256": sha256_bytes(receipt_raw),
            "size": len(receipt_raw),
            "receipt_sha256": receipt["receipt_sha256"],
        },
        "wheel": {
            "canonical_path": str(wheel_source),
            "sha256": sha256_bytes(wheel_raw),
            "size": len(wheel_raw),
        },
        "expected_fingerprint": expected_fingerprint,
    }


def _validate_active_runtime_release(
    active_alignment: Mapping[str, Any],
    *,
    active_path: Path,
    release: Mapping[str, Any],
) -> None:
    if active_alignment.get("schema_version") != "outcome-alignment.v1":
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_RUNTIME_RELEASE_REQUIRED",
            "live prepare requires an outcome alignment that binds the sealed runtime release",
        )
    repository_root = active_path.parent.parent.resolve()
    receipt = release["receipt"]
    wheel = release["wheel"]
    try:
        receipt_relative = Path(receipt["canonical_path"]).resolve().relative_to(repository_root).as_posix()
        wheel_relative = Path(wheel["canonical_path"]).resolve().relative_to(repository_root).as_posix()
    except ValueError as exc:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_RUNTIME_RELEASE_MISMATCH",
            "runtime receipt or wheel is outside the aligned repository",
        ) from exc
    fingerprint: RuntimeFingerprint = release["expected_fingerprint"]
    expected = {
        "controlled_validation": {
            "path": receipt_relative,
            "file_sha256": receipt["sha256"],
            "bytes": receipt["size"],
            "receipt_sha256": receipt["receipt_sha256"],
        },
        "runtime_wheel": {
            "path": wheel_relative,
            "file_sha256": wheel["sha256"],
            "bytes": wheel["size"],
            **fingerprint.to_dict(),
        },
    }
    if active_alignment.get("authorized_runtime") != expected:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_RUNTIME_RELEASE_MISMATCH",
            "active alignment does not bind the exact receipt, wheel, and installed fingerprint",
        )


def _schema(name: str) -> tuple[dict[str, Any], str]:
    try:
        if name not in SCHEMA_NAMES:
            raise ValueError("schema name is not part of the U3 contract")
        raw = (Path(__file__).resolve().parent.parent / "schemas" / name).read_bytes()
        value = json.loads(raw)
        Draft202012Validator.check_schema(value)
    except Exception as exc:
        raise LiveCampaignError("CAMPAIGN_SCHEMA_INVALID", f"invalid distributed schema {name}: {exc}") from exc
    return value, sha256_bytes(raw)


def _validate_schema(value: Mapping[str, Any], name: str) -> None:
    schema, _ = _schema(name)
    errors = sorted(Draft202012Validator(schema).iter_errors(dict(value)), key=lambda item: list(item.path))
    if errors:
        path = ".".join(str(part) for part in errors[0].path) or "$"
        raise LiveCampaignError(
            "CAMPAIGN_SCHEMA_MISMATCH", f"{name} at {path}: {errors[0].message}"
        )


def _execution_policy(campaign: Mapping[str, Any]) -> dict[str, Any]:
    config = campaign["config"]
    return {
        "provider": campaign["provider"],
        "requested_model": campaign["requested_model"],
        "expected_backend_model": campaign["expected_backend_model"],
        "allowed_tools": list(config["tool_contract"]["allowed_tools"]),
        "reasoning_effort": config["reasoning_effort"],
        "memory": config["memory"],
        "subagents": config["subagents"],
        "model_fallback": config["model_fallback"],
    }


def _refuse_over_budget_prepare_cells(campaign: Mapping[str, Any]) -> None:
    """Refuse prepare when a stage cell estimate exceeds remaining campaign tokens."""

    remaining = campaign.get("max_total_tokens")
    from .intake import validate_research_request
    from .usage_budget import estimate_usage, refuse_cells_exceeding_remaining_tokens

    estimates: list[dict[str, Any]] = []
    for stage in campaign["stages"]:
        payload = stage.get("input") if isinstance(stage.get("input"), Mapping) else {}
        requests: list[tuple[str, Mapping[str, Any]]] = []
        raw_request = payload.get("request")
        if isinstance(raw_request, Mapping):
            requests.append((str(stage["stage_id"]), raw_request))
        for index, reserve in enumerate(payload.get("reserve_requests") or []):
            if isinstance(reserve, Mapping):
                requests.append((f"{stage['stage_id']}-reserve-{index}", reserve))
        for name, raw in requests:
            sealed = validate_research_request(raw).to_dict()
            maximum = stage.get("maximum_provider_sessions")
            minimum = stage.get("minimum_provider_sessions")
            width = maximum if isinstance(maximum, int) and maximum > 0 else None
            if width is None and isinstance(minimum, int) and minimum > 0:
                width = minimum
            if width is None:
                if remaining is None:
                    from .search_plan import normalize_search_plan
                    plan = normalize_search_plan(sealed["search_plan"])
                    if (sealed.get("retrieval") != "none" and sealed.get("mode") not in {"BATCH", "BATCHES"}
                        and any(mode in {"x_first", "parallel"} for mode in (plan["default"], *plan["members"].values()))):
                        raise LiveCampaignError("HOST_COST_UNMEASURED",
                            f"{name} has potential host follow-up with no measured token projection")
                    continue
                raise LiveCampaignError(
                    "CAMPAIGN_CELL_WIDTH_REQUIRED",
                    f"{name} needs maximum_provider_sessions to estimate the cell; "
                    "width is not guessed as 8 or 16",
                )
            roster = {"members": [{}] * width}
            projection = estimate_usage(request=sealed, roster=roster)
            estimates.append({"stage_id": name, **projection})
    try:
        refuse_cells_exceeding_remaining_tokens(
            remaining=int(remaining) if remaining is not None else None, estimates=estimates
        )
    except Exception as exc:
        code = getattr(exc, "code", "CAMPAIGN_TOKEN_CEILING_EXCEEDED")
        raise LiveCampaignError(code, str(getattr(exc, "message", exc))) from exc


def validate_live_campaign(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the exact campaign stages and its self-describing seal."""

    if not isinstance(value, Mapping):
        raise LiveCampaignError("INVALID_CAMPAIGN", "live campaign must be an object")
    normalized = _json_object(canonical_json(value), label="live campaign")
    _validate_schema(normalized, "live-campaign.v1.schema.json")
    if normalized["campaign_sha256"] != live_campaign_sha256(normalized):
        raise LiveCampaignError("CAMPAIGN_HASH_MISMATCH", "live campaign hash does not match its content")
    stages = normalized["stages"]
    if tuple(stage["stage_id"] for stage in stages) != STAGE_ORDER:
        raise LiveCampaignError("CAMPAIGN_STAGE_ORDER_INVALID", "stages must be C0,C1,CAPACITY,C2,C3")
    for stage in stages:
        stage_id = stage["stage_id"]
        if stage["kind"] != STAGE_KINDS[stage_id]:
            raise LiveCampaignError("CAMPAIGN_STAGE_KIND_INVALID", f"{stage_id} has the wrong kind")
        if tuple(stage["depends_on"]) != STAGE_DEPENDENCIES[stage_id]:
            raise LiveCampaignError("CAMPAIGN_DEPENDENCIES_INVALID", f"{stage_id} dependencies are not exact")
        maximum = stage["maximum_provider_sessions"]
        if maximum is not None and maximum < stage["minimum_provider_sessions"]:
            raise LiveCampaignError("CAMPAIGN_SESSION_RANGE_INVALID", f"{stage_id} session range is impossible")
        criterion_ids = [item["criterion_id"] for item in stage["acceptance_criteria"]]
        if len(criterion_ids) != len(set(criterion_ids)):
            raise LiveCampaignError("CAMPAIGN_CRITERIA_DUPLICATED", f"{stage_id} criterion IDs repeat")
    by_id = {stage["stage_id"]: stage for stage in stages}
    for stage_id in ("C0", "C1", "C2", "C3"):
        request = by_id[stage_id]["input"].get("request")
        if not isinstance(request, Mapping):
            raise LiveCampaignError("CAMPAIGN_REQUEST_MISSING", f"{stage_id} requires input.request")
        try:
            validate_research_request(request)
        except Exception as exc:
            raise LiveCampaignError("CAMPAIGN_REQUEST_INVALID", f"{stage_id}: {exc}") from exc
    reserve_requests = by_id["C2"]["input"].get("reserve_requests")
    if not isinstance(reserve_requests, list) or len(reserve_requests) != 2:
        raise LiveCampaignError(
            "CAMPAIGN_RESERVE_PACK_INVALID", "C2 requires exactly two predeclared reserve requests"
        )
    for index, request in enumerate(reserve_requests):
        try:
            validate_research_request(request)
        except Exception as exc:
            raise LiveCampaignError(
                "CAMPAIGN_RESERVE_PACK_INVALID", f"reserve request {index}: {exc}"
            ) from exc
    pack = by_id["CAPACITY"]["input"].get("benchmark_pack")
    try:
        validate_capacity_benchmark_pack(pack)
    except Exception as exc:
        raise LiveCampaignError("CAMPAIGN_CAPACITY_PACK_INVALID", str(exc)) from exc
    return normalized


def validate_live_alignment(
    value: Mapping[str, Any], *, campaign: Mapping[str, Any]
) -> dict[str, Any]:
    normalized = _json_object(canonical_json(value), label="live campaign alignment")
    _validate_schema(normalized, "live-campaign-alignment.v1.schema.json")
    if normalized["owner_outcome_id"] != campaign["owner_outcome_id"]:
        raise LiveCampaignError("ALIGNMENT_OUTCOME_MISMATCH", "alignment owner outcome differs")
    authorized = normalized["authorized_campaign"]
    if authorized != {
        "campaign_id": campaign["campaign_id"],
        "campaign_sha256": campaign["campaign_sha256"],
    }:
        raise LiveCampaignError("ALIGNMENT_CAMPAIGN_MISMATCH", "alignment does not authorize these exact bytes")
    if normalized["alignment_id"] != campaign["governance_alignment_id"]:
        raise LiveCampaignError("ALIGNMENT_ID_MISMATCH", "campaign alignment ID differs")
    scope = normalized["authorization_scope"]
    policy = _execution_policy(campaign)
    for name, expected in (
        ("provider", policy["provider"]),
        ("requested_model", policy["requested_model"]),
        ("expected_backend_model", policy["expected_backend_model"]),
        ("allowed_tools", policy["allowed_tools"]),
        ("reasoning_effort", policy["reasoning_effort"]),
        ("memory", policy["memory"]),
        ("subagents", policy["subagents"]),
        ("model_fallback", policy["model_fallback"]),
    ):
        if scope[name] != expected:
            raise LiveCampaignError("ALIGNMENT_SCOPE_MISMATCH", f"alignment {name} differs")
    offline = campaign["offline_evaluation"]
    expected_offline_scope = {
        "judge_ids": [item["judge_id"] for item in offline["judges"]],
        "tools": offline["tools"],
        "web": offline["network"],
        "blinding": offline["blinding"],
        "maximum_total_calls": offline["maximum_total_calls"],
    }
    if scope["offline_judges"] != expected_offline_scope:
        raise LiveCampaignError(
            "ALIGNMENT_SCOPE_MISMATCH", "alignment offline judge scope differs"
        )
    return normalized


def _validate_active_campaign_binding(
    value: Mapping[str, Any],
    *,
    campaign: Mapping[str, Any],
    versioned_alignment: Mapping[str, Any],
    active_path: Path,
    campaign_source: Path | None = None,
) -> None:
    """Read back the enriched active pointer against the immutable campaign file.

    ``live-campaign-alignment.v1`` intentionally keeps only the semantic
    campaign identity.  The broader active outcome pointer adds the repository
    path plus raw byte bindings.  Treat that object as an exact five-field
    record: accepting a semantic subset alone would let a stale or substituted
    campaign file authorize provider calls.
    """

    authorized = value.get("authorized_campaign")
    semantic = versioned_alignment["authorized_campaign"]
    if not isinstance(authorized, Mapping) or {
        "campaign_id": authorized.get("campaign_id"),
        "campaign_sha256": authorized.get("campaign_sha256"),
    } != {
        "campaign_id": campaign["campaign_id"],
        "campaign_sha256": campaign["campaign_sha256"],
    } or {
        "campaign_id": authorized.get("campaign_id"),
        "campaign_sha256": authorized.get("campaign_sha256"),
    } != semantic:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_MISMATCH",
            "active alignment does not authorize the exact campaign identity",
        )

    relative = authorized.get("path")
    if not isinstance(relative, str) or not relative.strip():
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_PATH_MISMATCH",
            "active alignment does not name a campaign path",
        )
    pure = PurePosixPath(relative)
    if (
        pure.is_absolute()
        or not pure.parts
        or pure.parts[0] != "experiments"
        or pure.suffix != ".json"
        or any(part in {"", ".", ".."} for part in pure.parts)
        or "\\" in relative
    ):
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_PATH_MISMATCH",
            "active campaign path is not a safe experiments JSON path",
        )
    repository_root = active_path.parent.parent.resolve()
    try:
        campaign_path, campaign_raw = _safe_existing_file(
            repository_root.joinpath(*pure.parts), label="active-bound campaign manifest"
        )
        campaign_path.relative_to(repository_root)
    except (LiveCampaignError, ValueError) as exc:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_PATH_MISMATCH",
            "active campaign path is missing or escapes the repository",
        ) from exc
    if campaign_source is not None and campaign_path != campaign_source.resolve():
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_PATH_MISMATCH",
            "requested campaign source differs from the exact active-bound path",
        )

    expected = {
        **semantic,
        "path": relative,
        "file_sha256": sha256_bytes(campaign_raw),
        "bytes": len(campaign_raw),
    }
    if dict(authorized) != expected:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_RAW_BINDING_MISMATCH",
            "active campaign path, raw SHA-256, or byte size differs",
        )
    bound_campaign = validate_live_campaign(
        _json_object(campaign_raw, label="active-bound campaign manifest")
    )
    if bound_campaign != campaign:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_CAMPAIGN_CONTENT_MISMATCH",
            "active-bound campaign content differs from the requested campaign",
        )


def _validate_active_alignment(
    value: Mapping[str, Any],
    *,
    campaign: Mapping[str, Any],
    versioned_alignment: Mapping[str, Any],
    active_path: Path,
    versioned_path: Path,
    campaign_source: Path | None = None,
) -> dict[str, Any]:
    """Validate the trusted active pointer without rewriting either source.

    The active file may be the exact U3 live alignment or the repository's
    broader ``outcome-alignment.v1`` pointer.  The latter must carry an exact
    campaign binding and point to the separately immutable versioned record.
    """

    normalized = _json_object(canonical_json(value), label="active alignment")
    if normalized.get("schema_version") == ALIGNMENT_SCHEMA_VERSION:
        checked = validate_live_alignment(normalized, campaign=campaign)
        if checked != versioned_alignment:
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_MISMATCH",
                "active U3 alignment differs from its versioned source",
            )
        return checked
    if normalized.get("schema_version") != "outcome-alignment.v1":
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_INVALID", "trusted active alignment has an unsupported schema"
        )
    for field, expected in (
        ("alignment_id", versioned_alignment["alignment_id"]),
        ("owner_outcome_id", campaign["owner_outcome_id"]),
        ("decision", "AUTHORIZE_EXACT_U3_LIVE_CAMPAIGN_INDEPENDENT_OF_U2"),
    ):
        if normalized.get(field) != expected:
            raise LiveCampaignError("ACTIVE_ALIGNMENT_MISMATCH", f"active {field} differs")
    _validate_active_campaign_binding(
        normalized,
        campaign=campaign,
        versioned_alignment=versioned_alignment,
        active_path=active_path,
        campaign_source=campaign_source,
    )
    allowed = normalized.get("allowed_actions")
    required_allowed = {
        "external_run_allowed": True,
        "provider_calls_allowed": True,
        "live_canaries_allowed": True,
        "paid_call_allowed": True,
        "offline_judge_calls_allowed": True,
    }
    if not isinstance(allowed, Mapping) or any(allowed.get(name) is not expected for name, expected in required_allowed.items()):
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_FORBIDS_LIVE", "active alignment does not permit this campaign"
        )
    if any(
        allowed.get(name) is not False
        for name in (
            "new_purchase_allowed",
            "provider_fallback_allowed",
            "supervisor_mutation_allowed",
            "deploy_allowed",
            "gateway_changes_allowed",
            "cron_changes_allowed",
        )
    ):
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_SCOPE_TOO_BROAD", "active alignment expands forbidden U3 actions"
        )
    relative = normalized.get("versioned_alignment_path")
    if not isinstance(relative, str) or not relative.strip():
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_MISMATCH", "active alignment has no versioned_alignment_path"
        )
    try:
        # governance/active-slice-alignment.v1.json -> repository root
        repository_root = active_path.parent.parent
        pointed = (repository_root / relative).resolve(strict=True)
    except OSError as exc:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_MISMATCH", "active versioned alignment pointer is missing"
        ) from exc
    if pointed != versioned_path:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_MISMATCH", "active pointer names another versioned alignment"
        )
    try:
        versioned_raw = pointed.read_bytes()
    except OSError as exc:
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_MISMATCH", "active versioned alignment cannot be read"
        ) from exc
    if (
        normalized.get("versioned_alignment_sha256") != sha256_bytes(versioned_raw)
        or normalized.get("versioned_alignment_bytes") != len(versioned_raw)
    ):
        raise LiveCampaignError(
            "ACTIVE_ALIGNMENT_VERSIONED_BINDING_MISMATCH",
            "active versioned alignment raw SHA-256 or byte size differs",
        )
    return normalized


@dataclass(frozen=True)
class LiveStageContext:
    root: Path
    campaign: dict[str, Any]
    authorization: dict[str, Any]
    stage: dict[str, Any]
    attempt_token: dict[str, Any]
    attempt_token_path: Path

    def invocation_authorizer(self) -> "LiveCampaignAttemptAuthorizer":
        return LiveCampaignAttemptAuthorizer(self.attempt_token_path)


class LiveCampaignStore:
    """Durable state and immutable receipts for one or more U3 campaigns."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).expanduser().resolve()
        self.base = self.root / "live-campaigns"
        self.base.mkdir(parents=True, exist_ok=True)
        if self.base.is_symlink() or _is_reparse(self.base):
            raise LiveCampaignError("UNSAFE_CAMPAIGN_ROOT", "live-campaigns is redirected")

    def _campaign_root(self, campaign_id: str) -> Path:
        if not _ID.fullmatch(campaign_id):
            raise LiveCampaignError("INVALID_CAMPAIGN_ID", "campaign_id has unsafe characters")
        # Logical IDs stay in JSON/URIs; bounded physical names avoid Windows
        # MAX_PATH failures once stage/attempt/provider evidence is nested.
        return self.base / ("campaign-" + sha256_bytes(campaign_id.encode("utf-8"))[:20])

    @staticmethod
    def _read_canonical(path: Path, *, label: str) -> dict[str, Any]:
        _, raw = _safe_existing_file(path, label=label)
        value = _json_object(raw, label=label)
        if raw != canonical_json(value) + b"\n":
            raise LiveCampaignError("CAMPAIGN_CANONICAL_BYTES_REQUIRED", f"{label} is not canonical")
        return value

    @staticmethod
    def _write_once(path: Path, value: Mapping[str, Any]) -> dict[str, Any]:
        content = canonical_json(value) + b"\n"
        if path.exists():
            _, current = _safe_existing_file(path, label=str(path))
            if current != content:
                raise LiveCampaignError("CAMPAIGN_IMMUTABLE_CONFLICT", f"different bytes already exist: {path}")
        else:
            atomic_write(path, content)
        return {"path": path.name, "sha256": sha256_bytes(content), "size": len(content)}

    @staticmethod
    def _state_hash(value: Mapping[str, Any]) -> str:
        return _unsigned_sha256(value, "state_sha256")

    def _load_state(self, campaign_root: Path) -> dict[str, Any]:
        state = self._read_canonical(campaign_root / "state.v1.json", label="campaign state")
        if state.get("state_sha256") != self._state_hash(state):
            raise LiveCampaignError("CAMPAIGN_STATE_HASH_MISMATCH", "campaign state hash mismatch")
        return state

    def _write_state(self, campaign_root: Path, value: Mapping[str, Any]) -> dict[str, Any]:
        body = deepcopy(dict(value))
        body["state_sha256"] = self._state_hash(body)
        atomic_write(campaign_root / "state.v1.json", canonical_json(body) + b"\n")
        return body

    @staticmethod
    def _event_hash(event: Mapping[str, Any]) -> str:
        return _unsigned_sha256(event, "event_hash")

    def _append_event(
        self, campaign_root: Path, event_type: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        events_path = campaign_root / "events.v1.jsonl"
        previous_hash: str | None = None
        sequence = 1
        if events_path.exists():
            lines = events_path.read_text(encoding="utf-8").splitlines()
            if lines:
                previous = json.loads(lines[-1])
                previous_hash = previous.get("event_hash")
                sequence = int(previous.get("sequence", 0)) + 1
        event = {
            "schema_version": "live-campaign-event.v1",
            "sequence": sequence,
            "event_type": event_type,
            "payload": dict(payload),
            "previous_event_hash": previous_hash,
            "occurred_at": utc_now(),
        }
        event["event_hash"] = self._event_hash(event)
        with events_path.open("ab") as handle:
            handle.write(canonical_json(event) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event

    @staticmethod
    def _stage(campaign: Mapping[str, Any], stage_id: str) -> dict[str, Any]:
        for value in campaign["stages"]:
            if value["stage_id"] == stage_id:
                return deepcopy(value)
        raise LiveCampaignError("CAMPAIGN_STAGE_NOT_FOUND", f"unknown stage {stage_id}")

    @staticmethod
    def _progression_path(campaign_root: Path, stage_id: str) -> Path:
        if stage_id not in STAGE_ORDER:
            raise LiveCampaignError("CAMPAIGN_STAGE_NOT_FOUND", f"unknown stage {stage_id}")
        return campaign_root / "stage-authorizations" / f"{stage_id}.v1.json"

    def _dependency_receipt_bindings(
        self,
        campaign_root: Path,
        state: Mapping[str, Any],
        stage: Mapping[str, Any],
    ) -> list[dict[str, str]]:
        bindings: list[dict[str, str]] = []
        for dependency in stage["depends_on"]:
            dependency_state = state["stages"][dependency]
            if dependency_state["status"] != "PASS":
                raise LiveCampaignError(
                    "CAMPAIGN_DEPENDENCY_NOT_PASS", f"{dependency} has not passed"
                )
            relative = dependency_state.get("receipt_path")
            if not isinstance(relative, str):
                raise LiveCampaignError(
                    "STAGE_RECEIPT_MISSING", f"{dependency} has no receipt"
                )
            receipt = self._read_canonical(
                campaign_root.joinpath(*PurePosixPath(relative).parts),
                label=f"{dependency} progression dependency receipt",
            )
            if (
                receipt.get("status") != "PASS"
                or receipt.get("stage_id") != dependency
                or receipt.get("receipt_sha256") != stage_receipt_sha256(receipt)
            ):
                raise LiveCampaignError(
                    "STAGE_PROGRESSION_DEPENDENCY_INVALID",
                    f"{dependency} receipt cannot authorize progression",
                )
            bindings.append(
                {
                    "stage_id": dependency,
                    "receipt_sha256": receipt["receipt_sha256"],
                }
            )
        return bindings

    def _validate_stage_progression(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        state: Mapping[str, Any],
        stage: Mapping[str, Any],
        progression: Mapping[str, Any],
    ) -> dict[str, Any]:
        required = {
            "schema_version",
            "campaign_id",
            "campaign_sha256",
            "authorization_sha256",
            "stage_id",
            "stage_sha256",
            "owner_id",
            "decision",
            "dependency_receipts",
            "idempotency_key",
            "created_at",
            "progression_sha256",
        }
        if set(progression) != required:
            raise LiveCampaignError(
                "STAGE_PROGRESSION_INVALID",
                "stage progression fields differ from the frozen record",
            )
        expected = {
            "schema_version": STAGE_PROGRESSION_SCHEMA_VERSION,
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "stage_id": stage["stage_id"],
            "stage_sha256": stage_sha256(stage),
            "owner_id": authorization["owner_id"],
            "decision": "AUTHORIZE_NEXT_STAGE_AFTER_OWNER_RECONCILIATION",
            "dependency_receipts": self._dependency_receipt_bindings(
                campaign_root, state, stage
            ),
        }
        if any(progression.get(name) != value for name, value in expected.items()):
            raise LiveCampaignError(
                "STAGE_PROGRESSION_BINDING_STALE",
                "stage progression differs from owner, campaign, stage, or dependency receipts",
            )
        if (
            not isinstance(progression.get("idempotency_key"), str)
            or not str(progression["idempotency_key"]).strip()
            or len(str(progression["idempotency_key"])) > 256
            or not isinstance(progression.get("created_at"), str)
            or not str(progression["created_at"]).strip()
            or progression.get("progression_sha256")
            != stage_progression_sha256(progression)
        ):
            raise LiveCampaignError(
                "STAGE_PROGRESSION_INVALID",
                "stage progression idempotency, timestamp, or hash is invalid",
            )
        return deepcopy(dict(progression))

    def _read_stage_progression(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        state: Mapping[str, Any],
        stage: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        path = self._progression_path(campaign_root, str(stage["stage_id"]))
        if not path.exists():
            return None
        value = self._read_canonical(path, label=f"{stage['stage_id']} stage progression")
        return self._validate_stage_progression(
            campaign_root, campaign, authorization, state, stage, value
        )

    def _stage_is_authorized(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        state: Mapping[str, Any],
        stage: Mapping[str, Any],
    ) -> bool:
        stage_id = str(stage["stage_id"])
        if stage_id in authorization["authorized_stage_ids"]:
            return True
        return (
            self._read_stage_progression(
                campaign_root, campaign, authorization, state, stage
            )
            is not None
        )

    def _verify_stage_progressions(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> None:
        directory = campaign_root / "stage-authorizations"
        if directory.exists():
            if not directory.is_dir() or directory.is_symlink() or _is_reparse(directory):
                raise LiveCampaignError(
                    "STAGE_PROGRESSION_INVALID",
                    "stage authorization directory is not a local regular directory",
                )
            expected_names = {f"{stage_id}.v1.json" for stage_id in STAGE_ORDER}
            observed_names = {path.name for path in directory.iterdir()}
            if not observed_names <= expected_names:
                raise LiveCampaignError(
                    "STAGE_PROGRESSION_INVALID",
                    "stage authorization directory contains an unknown record",
                )
        for stage_id in STAGE_ORDER:
            stage = self._stage(campaign, stage_id)
            progression = self._read_stage_progression(
                campaign_root, campaign, authorization, state, stage
            )
            if (
                state["stages"][stage_id]["status"] != "PENDING"
                and stage_id not in authorization["authorized_stage_ids"]
                and progression is None
            ):
                raise LiveCampaignError(
                    "STAGE_AUTHORIZATION_MISSING",
                    f"{stage_id} ran without an owner-bound progression record",
                )

    def prepare(
        self,
        *,
        campaign_path: str | os.PathLike[str],
        alignment_path: str | os.PathLike[str],
        owner_id: str,
        runtime_validation_receipt_path: str | os.PathLike[str] | None = None,
        runtime_wheel_sha256: str | None = None,
        idempotency_key: str,
        _controlled_rehearsal: bool = False,
    ) -> dict[str, Any]:
        if not _ID.fullmatch(owner_id):
            raise LiveCampaignError("INVALID_CAMPAIGN_OWNER", "owner_id is invalid")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 256:
            raise LiveCampaignError("INVALID_IDEMPOTENCY_KEY", "idempotency key is required")
        if runtime_wheel_sha256 is not None and not _SHA256.fullmatch(runtime_wheel_sha256):
            raise LiveCampaignError("INVALID_RUNTIME_WHEEL_HASH", "wheel SHA-256 is invalid")
        if _controlled_rehearsal:
            if runtime_validation_receipt_path is not None or runtime_wheel_sha256 is None:
                raise LiveCampaignError(
                    "CONTROLLED_REHEARSAL_BINDING_INVALID",
                    "controlled rehearsal requires only an explicit fixture wheel SHA-256",
                )
        elif runtime_validation_receipt_path is None:
            raise LiveCampaignError(
                "RUNTIME_VALIDATION_RECEIPT_REQUIRED",
                "live prepare requires the sealed controlled-validation receipt",
            )
        campaign_source, campaign_raw = _safe_existing_file(campaign_path, label="campaign manifest")
        campaign = validate_live_campaign(_json_object(campaign_raw, label="campaign manifest"))
        _refuse_over_budget_prepare_cells(campaign)
        alignment_source, alignment_raw = _safe_existing_file(alignment_path, label="campaign alignment")
        alignment = validate_live_alignment(
            _json_object(alignment_raw, label="campaign alignment"), campaign=campaign
        )
        active_configured = os.environ.get("RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH")
        if not active_configured:
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_REQUIRED",
                "RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH must name the trusted active U3 alignment",
            )
        active_source, active_raw = _safe_existing_file(
            active_configured, label="trusted active alignment"
        )
        active_alignment = _validate_active_alignment(
            _json_object(active_raw, label="trusted active alignment"),
            campaign=campaign,
            versioned_alignment=alignment,
            active_path=active_source,
            versioned_path=alignment_source,
            campaign_source=campaign_source,
        )
        release: dict[str, Any] | None = None
        if not _controlled_rehearsal:
            release = _runtime_release_from_receipt(
                runtime_validation_receipt_path,
                campaign=campaign,
            )
            _validate_active_runtime_release(
                active_alignment,
                active_path=active_source,
                release=release,
            )
            sealed_wheel_sha256 = str(release["wheel"]["sha256"])
            if (
                runtime_wheel_sha256 is not None
                and runtime_wheel_sha256 != sealed_wheel_sha256
            ):
                raise LiveCampaignError(
                    "RUNTIME_RELEASE_WHEEL_MISMATCH",
                    "operator wheel SHA-256 differs from the sealed receipt",
                )
            runtime_wheel_sha256 = sealed_wheel_sha256
        active_canonical = canonical_json(active_alignment) + b"\n"
        campaign_root = self._campaign_root(campaign["campaign_id"])
        fingerprint = runtime_fingerprint()
        if release is not None and fingerprint != release["expected_fingerprint"]:
            raise LiveCampaignError(
                "RUNTIME_RELEASE_FINGERPRINT_MISMATCH",
                "installed runtime tree does not equal the tree implied by the sealed wheel receipt",
            )
        assert runtime_wheel_sha256 is not None
        schema_bindings = [
            {"name": name, "sha256": _schema(name)[1]} for name in SCHEMA_NAMES
        ]
        authorization: dict[str, Any] = {
            "schema_version": AUTHORIZATION_SCHEMA_VERSION,
            "authorization_id": "auth_"
            + sha256_bytes(
                canonical_json(
                    {
                        "campaign_sha256": campaign["campaign_sha256"],
                        "owner_id": owner_id,
                        "archive_root": str(self.root),
                        "idempotency_key": idempotency_key,
                    }
                )
            )[:32],
            "campaign_id": campaign["campaign_id"],
            "campaign_version": campaign["version"],
            "campaign_sha256": campaign["campaign_sha256"],
            "manifest_artifact": {
                "path": "manifest.v1.json",
                "sha256": sha256_bytes(canonical_json(campaign) + b"\n"),
                "size": len(canonical_json(campaign) + b"\n"),
            },
            "alignment": {
                "alignment_id": alignment["alignment_id"],
                "canonical_path": str(alignment_source),
                "sha256": sha256_bytes(alignment_raw),
                "size": len(alignment_raw),
            },
            "active_alignment_at_prepare": {
                "alignment_id": active_alignment["alignment_id"],
                "schema_version": active_alignment["schema_version"],
                "canonical_path": str(active_source),
                "sha256": sha256_bytes(active_canonical),
                "size": len(active_canonical),
            },
            "archive_root": str(self.root),
            "owner_id": owner_id,
            "runtime": {
                "version": __version__,
                **fingerprint.to_dict(),
                "wheel_sha256": runtime_wheel_sha256,
                "assurance_mode": (
                    "CONTROLLED_REHEARSAL" if _controlled_rehearsal else "LIVE_SEALED"
                ),
                "validation_receipt": (
                    deepcopy(release["receipt"]) if release is not None else None
                ),
                "wheel_artifact": (
                    deepcopy(release["wheel"]) if release is not None else None
                ),
            },
            "execution_policy": _execution_policy(campaign),
            "authorized_stage_ids": _initial_authorized_stage_ids(
                active_alignment,
                controlled_rehearsal=_controlled_rehearsal,
            ),
            "idempotency_key": idempotency_key,
            "schema_bindings": schema_bindings,
            "created_at": utc_now(),
        }
        authorization["authorization_sha256"] = authorization_sha256(authorization)
        _validate_schema(authorization, "live-campaign-authorization.v1.schema.json")
        if campaign_root.exists():
            existing_campaign = self._read_canonical(campaign_root / "manifest.v1.json", label="campaign manifest")
            existing_authorization = self._read_canonical(
                campaign_root / "authorization.v1.json", label="campaign authorization"
            )
            # created_at is intentionally stable on replay; compare every semantic binding.
            comparable = deepcopy(authorization)
            comparable["created_at"] = existing_authorization.get("created_at")
            comparable["authorization_sha256"] = authorization_sha256(comparable)
            if existing_campaign != campaign or existing_authorization != comparable:
                raise LiveCampaignError(
                    "CAMPAIGN_PREPARE_CONFLICT",
                    "campaign_id already exists with different bytes, owner, runtime, or key",
                )
            verification = self.verify(campaign["campaign_id"], runtime_wheel_sha256=runtime_wheel_sha256)
            return {"operation": "prepare", "replayed": True, **verification}
        campaign_root.mkdir(parents=True, exist_ok=False)
        (campaign_root / "stages").mkdir()
        self._write_once(campaign_root / "manifest.v1.json", campaign)
        self._write_once(campaign_root / "alignment.v1.json", alignment)
        self._write_once(campaign_root / "active-alignment-at-prepare.v1.json", active_alignment)
        self._write_once(campaign_root / "authorization.v1.json", authorization)
        state = {
            "schema_version": "live-campaign-state.v1",
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "campaign_status": "PREPARED",
            "preflight_status": "PENDING",
            "revision": 0,
            "stages": {
                stage_id: {
                    "status": "PENDING",
                    "attempt_id": None,
                    "receipt_path": None,
                }
                for stage_id in STAGE_ORDER
            },
            "updated_at": utc_now(),
        }
        self._write_state(campaign_root, state)
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            self._append_event(
                campaign_root,
                "CAMPAIGN_PREPARED",
                {
                    "campaign_source_sha256": sha256_bytes(campaign_raw),
                    "campaign_source_path": str(campaign_source),
                    "authorization_sha256": authorization["authorization_sha256"],
                },
            )
        verification = self.verify(campaign["campaign_id"], runtime_wheel_sha256=runtime_wheel_sha256)
        return {"operation": "prepare", "replayed": False, **verification}

    def prepare_controlled_rehearsal(
        self,
        *,
        campaign_path: str | os.PathLike[str],
        alignment_path: str | os.PathLike[str],
        owner_id: str,
        runtime_wheel_sha256: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare deterministic fixture evidence without granting a live release.

        This method exists only to bootstrap and regression-test the controlled
        receipt that live ``prepare`` subsequently requires.  The assurance
        mode is retained in the immutable authorization so it cannot be
        mistaken for an installed, receipt-bound runtime.
        """

        return self.prepare(
            campaign_path=campaign_path,
            alignment_path=alignment_path,
            owner_id=owner_id,
            runtime_wheel_sha256=runtime_wheel_sha256,
            idempotency_key=idempotency_key,
            _controlled_rehearsal=True,
        )

    def _load_core(self, campaign_id: str) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
        campaign_root = self._campaign_root(campaign_id)
        campaign = validate_live_campaign(
            self._read_canonical(campaign_root / "manifest.v1.json", label="campaign manifest")
        )
        authorization = self._read_canonical(
            campaign_root / "authorization.v1.json", label="campaign authorization"
        )
        _validate_schema(authorization, "live-campaign-authorization.v1.schema.json")
        if authorization["authorization_sha256"] != authorization_sha256(authorization):
            raise LiveCampaignError("AUTHORIZATION_HASH_MISMATCH", "authorization hash mismatch")
        state = self._load_state(campaign_root)
        for actual, expected, label in (
            (authorization["campaign_sha256"], campaign["campaign_sha256"], "authorization campaign"),
            (state["campaign_sha256"], campaign["campaign_sha256"], "state campaign"),
            (state["authorization_sha256"], authorization["authorization_sha256"], "state authorization"),
            (authorization["archive_root"], str(self.root), "archive root"),
        ):
            if actual != expected:
                raise LiveCampaignError("CAMPAIGN_BINDING_STALE", f"{label} binding is stale")
        return campaign_root, campaign, authorization, state

    def _verify_external_alignment(
        self, campaign_root: Path, campaign: Mapping[str, Any], authorization: Mapping[str, Any]
    ) -> None:
        stored = self._read_canonical(campaign_root / "alignment.v1.json", label="stored alignment")
        validate_live_alignment(stored, campaign=campaign)
        reference = authorization["alignment"]
        path, raw = _safe_existing_file(reference["canonical_path"], label="source alignment")
        if str(path) != reference["canonical_path"] or len(raw) != reference["size"] or sha256_bytes(raw) != reference["sha256"]:
            raise LiveCampaignError("ALIGNMENT_BINDING_STALE", "source alignment bytes drifted")
        if _json_object(raw, label="source alignment") != stored:
            raise LiveCampaignError("ALIGNMENT_BINDING_STALE", "stored and source alignment differ")
        active_stored = self._read_canonical(
            campaign_root / "active-alignment-at-prepare.v1.json",
            label="active alignment at prepare",
        )
        active_reference = authorization["active_alignment_at_prepare"]
        if (
            active_stored.get("alignment_id") != active_reference["alignment_id"]
            or active_stored.get("schema_version") != active_reference["schema_version"]
        ):
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_BINDING_STALE", "stored active alignment identity drifted"
            )
        stored_raw = canonical_json(active_stored) + b"\n"
        # Historical verification binds the prepared copy. Current activeness
        # is rechecked separately before each token/grant so future slices do
        # not invalidate an already terminal campaign archive.
        if (
            len(stored_raw) != active_reference["size"]
            or sha256_bytes(stored_raw) != active_reference["sha256"]
        ):
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_BINDING_STALE", "prepared active alignment copy drifted"
            )

    def _require_current_active_alignment(
        self,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
    ) -> None:
        configured = os.environ.get("RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH")
        if not configured:
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_REQUIRED",
                "trusted active U3 alignment is required before live authority is issued",
            )
        path, raw = _safe_existing_file(configured, label="trusted active alignment")
        current = _json_object(raw, label="trusted active alignment")
        current_canonical = canonical_json(current) + b"\n"
        reference = authorization["active_alignment_at_prepare"]
        if (
            str(path) != reference["canonical_path"]
            or len(current_canonical) != reference["size"]
            or sha256_bytes(current_canonical) != reference["sha256"]
        ):
            raise LiveCampaignError(
                "ACTIVE_ALIGNMENT_NOT_CURRENT", "trusted active alignment changed after prepare"
            )
        versioned_path = Path(authorization["alignment"]["canonical_path"])
        stored_versioned = self._read_canonical(
            self._campaign_root(campaign["campaign_id"]) / "alignment.v1.json",
            label="stored versioned alignment",
        )
        _validate_active_alignment(
            current,
            campaign=campaign,
            versioned_alignment=stored_versioned,
            active_path=path,
            versioned_path=versioned_path,
        )

    def _verify_runtime(
        self,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        runtime_wheel_sha256: str | None,
    ) -> None:
        current = runtime_fingerprint().to_dict()
        expected = authorization["runtime"]
        if expected["version"] != __version__:
            raise LiveCampaignError("CAMPAIGN_RUNTIME_STALE", "runtime version changed")
        for field in (
            "distribution_tree_sha256",
            "distribution_file_count",
            "distribution_total_bytes",
        ):
            if expected[field] != current[field]:
                raise LiveCampaignError("CAMPAIGN_RUNTIME_STALE", "installed runtime bytes changed")
        if runtime_wheel_sha256 is not None and expected["wheel_sha256"] != runtime_wheel_sha256:
            raise LiveCampaignError("CAMPAIGN_RUNTIME_STALE", "wheel binding changed")
        assurance_mode = expected.get("assurance_mode")
        if assurance_mode == "LIVE_SEALED":
            receipt_ref = expected.get("validation_receipt")
            wheel_ref = expected.get("wheel_artifact")
            if not isinstance(receipt_ref, Mapping) or not isinstance(wheel_ref, Mapping):
                raise LiveCampaignError(
                    "CAMPAIGN_RUNTIME_STALE", "sealed runtime release references are missing"
                )
            release = _runtime_release_from_receipt(
                str(receipt_ref.get("canonical_path", "")),
                campaign=campaign,
            )
            if release["receipt"] != dict(receipt_ref) or release["wheel"] != dict(wheel_ref):
                raise LiveCampaignError(
                    "CAMPAIGN_RUNTIME_STALE", "sealed receipt or wheel binding changed"
                )
            if release["expected_fingerprint"].to_dict() != current:
                raise LiveCampaignError(
                    "CAMPAIGN_RUNTIME_STALE",
                    "installed runtime no longer equals the sealed wheel fingerprint",
                )
        elif assurance_mode == "CONTROLLED_REHEARSAL":
            if expected.get("validation_receipt") is not None or expected.get("wheel_artifact") is not None:
                raise LiveCampaignError(
                    "CAMPAIGN_RUNTIME_STALE", "controlled rehearsal contains live release references"
                )
        else:
            raise LiveCampaignError(
                "CAMPAIGN_RUNTIME_STALE", "runtime assurance mode is missing or invalid"
            )
        expected_bindings = authorization["schema_bindings"]
        actual_bindings = [{"name": name, "sha256": _schema(name)[1]} for name in SCHEMA_NAMES]
        if expected_bindings != actual_bindings:
            raise LiveCampaignError("CAMPAIGN_SCHEMA_STALE", "distributed campaign schemas changed")

    def _verify_events(self, campaign_root: Path) -> int:
        path = campaign_root / "events.v1.jsonl"
        _, raw = _safe_existing_file(path, label="campaign event journal")
        previous: str | None = None
        count = 0
        for count, line in enumerate(raw.splitlines(), start=1):
            event = _json_object(line, label=f"campaign event {count}")
            if event.get("sequence") != count or event.get("previous_event_hash") != previous:
                raise LiveCampaignError("CAMPAIGN_EVENT_CHAIN_INVALID", "event chain order/hash is invalid")
            if event.get("event_hash") != self._event_hash(event):
                raise LiveCampaignError("CAMPAIGN_EVENT_CHAIN_INVALID", "event content hash is invalid")
            previous = event["event_hash"]
        if count == 0:
            raise LiveCampaignError("CAMPAIGN_EVENT_CHAIN_INVALID", "event journal is empty")
        return count

    def _artifact_ref(self, path: Path) -> dict[str, Any]:
        resolved, raw = _safe_existing_file(path, label="campaign evidence")
        try:
            relative = resolved.relative_to(self.root).as_posix()
        except ValueError as exc:
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_ESCAPES_ARCHIVE", str(path)) from exc
        return {"path": relative, "sha256": sha256_bytes(raw), "size": len(raw)}

    def _verify_artifact_ref(self, reference: Mapping[str, Any]) -> None:
        raw_path = reference.get("path")
        if not isinstance(raw_path, str):
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_INVALID", "evidence path is missing")
        pure = PurePosixPath(raw_path)
        if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_INVALID", "evidence path is unsafe")
        resolved, raw = _safe_existing_file(self.root.joinpath(*pure.parts), label="campaign evidence")
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_ESCAPES_ARCHIVE", raw_path) from exc
        if len(raw) != reference.get("size") or sha256_bytes(raw) != reference.get("sha256"):
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_DRIFT", raw_path)

    @staticmethod
    def _attempt_directory(
        campaign_root: Path, stage_id: str, attempt_id: str
    ) -> Path:
        return (
            campaign_root
            / "stages"
            / stage_id
            / "attempts"
            / ("attempt-" + attempt_id.removeprefix("attempt_")[:20])
        )

    def _read_evidence_json(
        self, reference: Mapping[str, Any]
    ) -> Any | None:
        """Read the exact bytes named by a stage evidence reference.

        Stage evidence can include binary provider traces and text files, so a
        non-JSON artifact is not itself an error.  A JSON artifact is parsed
        only after its path, size, and digest have been rechecked in the same
        read used for receipt discovery.
        """

        raw_path = reference.get("path")
        if not isinstance(raw_path, str):
            raise LiveCampaignError(
                "CAMPAIGN_EVIDENCE_INVALID", "evidence path is missing"
            )
        pure = PurePosixPath(raw_path)
        if pure.is_absolute() or not pure.parts or any(
            part in {"", ".", ".."} for part in pure.parts
        ):
            raise LiveCampaignError(
                "CAMPAIGN_EVIDENCE_INVALID", "evidence path is unsafe"
            )
        resolved, raw = _safe_existing_file(
            self.root.joinpath(*pure.parts), label="campaign evidence"
        )
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise LiveCampaignError(
                "CAMPAIGN_EVIDENCE_ESCAPES_ARCHIVE", raw_path
            ) from exc
        if (
            len(raw) != reference.get("size")
            or sha256_bytes(raw) != reference.get("sha256")
        ):
            raise LiveCampaignError("CAMPAIGN_EVIDENCE_DRIFT", raw_path)
        try:
            return json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            return None

    @staticmethod
    def _walk_evidence_json(value: Any) -> Sequence[Mapping[str, Any]]:
        """Return every object in one bounded retained JSON document."""

        output: list[Mapping[str, Any]] = []
        stack = [value]
        visited = 0
        while stack:
            current = stack.pop()
            visited += 1
            if visited > 1_000_000:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_EVIDENCE_INVALID",
                    "retained provider evidence exceeds the validation node envelope",
                )
            if isinstance(current, Mapping):
                output.append(current)
                stack.extend(current.values())
            elif isinstance(current, list):
                stack.extend(current)
        return output

    def _stage_provider_receipts(
        self, evidence: Sequence[Mapping[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Discover complete Grok receipts only inside retained stage evidence."""

        by_grant: dict[str, dict[str, Any]] = {}
        for reference in evidence:
            value = self._read_evidence_json(reference)
            if value is None:
                continue
            for candidate in self._walk_evidence_json(value):
                if candidate.get("provider") != "grok-cli" or not (
                    "provider_artifact_paths" in candidate
                    or "authorization_grant_sha256" in candidate
                ):
                    continue
                receipt = deepcopy(dict(candidate))
                grant_sha256 = receipt.get("authorization_grant_sha256")
                if not isinstance(grant_sha256, str) or not _SHA256.fullmatch(
                    grant_sha256
                ):
                    raise LiveCampaignError(
                        "STAGE_PROVIDER_RECEIPT_INVALID",
                        "retained Grok receipt has no live authorization grant",
                    )
                previous = by_grant.get(grant_sha256)
                if previous is not None and previous != receipt:
                    raise LiveCampaignError(
                        "STAGE_PROVIDER_RECEIPT_CONFLICT",
                        "retained evidence contains conflicting receipts for one grant",
                    )
                by_grant[grant_sha256] = receipt
        return by_grant

    def _validate_pass_run_seals(
        self,
        stage: Mapping[str, Any],
        run_ids: Sequence[str],
        evidence: Sequence[Mapping[str, Any]],
    ) -> None:
        """Require exact original seal refs and current archive validity for PASS."""

        if stage.get("stage_id") == "CAPACITY":
            return
        seal_refs: dict[str, list[Mapping[str, Any]]] = {}
        for reference in evidence:
            raw_path = reference.get("path")
            if not isinstance(raw_path, str):
                continue
            parts = PurePosixPath(raw_path).parts
            if len(parts) != 3 or parts[0] != "runs" or parts[2] != "seal-manifest.v1.json":
                continue
            seal_refs.setdefault(parts[1], []).append(reference)

        for run_id in run_ids:
            references = seal_refs.get(run_id, [])
            if len(references) != 1:
                raise LiveCampaignError(
                    "STAGE_RUN_SEAL_REFERENCE_MISSING",
                    f"PASS requires one exact seal-manifest reference for {run_id}",
                )

        # Verify every run seal named as evidence, including PROFILE's
        # non-provider qualification archives.  RunArchive.verify checks the
        # full inventory directly without loading large traces into the
        # campaign's bounded JSON evidence scanner.
        for run_id, references in seal_refs.items():
            if len(references) != 1:
                raise LiveCampaignError(
                    "STAGE_RUN_SEAL_REFERENCE_INVALID",
                    f"duplicate seal-manifest references for {run_id}",
                )
            try:
                archive = RunArchive(self.root, run_id)
                expected_path = archive.seal_path.resolve(strict=True)
                referenced_path = self.root.joinpath(
                    *PurePosixPath(str(references[0]["path"])).parts
                ).resolve(strict=True)
                verification = archive.verify()
            except Exception as exc:
                raise LiveCampaignError(
                    "STAGE_RUN_ARCHIVE_INVALID",
                    f"cannot verify sealed run {run_id}: {exc}",
                ) from exc
            if referenced_path != expected_path:
                raise LiveCampaignError(
                    "STAGE_RUN_SEAL_REFERENCE_INVALID",
                    f"seal reference is not canonical for {run_id}",
                )
            if not verification.valid or not verification.sealed:
                raise LiveCampaignError(
                    "STAGE_RUN_ARCHIVE_INVALID",
                    f"sealed run {run_id} no longer verifies: {list(verification.errors)}",
                )

    def _stage_invocation_grants(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        stage: Mapping[str, Any],
        token: Mapping[str, Any],
    ) -> list[tuple[dict[str, Any], Path]]:
        """Read exact grants and bind each to its immutable journal event."""

        attempt_dir = self._attempt_directory(
            campaign_root, str(stage["stage_id"]), str(token["attempt_id"])
        )
        grants_dir = attempt_dir / "grants"
        if not grants_dir.is_dir() or grants_dir.is_symlink() or _is_reparse(grants_dir):
            raise LiveCampaignError(
                "STAGE_PROVIDER_GRANTS_MISSING",
                "PASS requires at least one retained provider invocation grant",
            )
        entries = sorted(grants_dir.iterdir(), key=lambda item: item.name)
        if not entries:
            raise LiveCampaignError(
                "STAGE_PROVIDER_GRANTS_MISSING",
                "PASS requires at least one retained provider invocation grant",
            )
        if any(
            not item.is_file()
            or item.is_symlink()
            or _is_reparse(item)
            or re.fullmatch(r"grant-[a-f0-9]{20}\.json", item.name) is None
            for item in entries
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_GRANT_INVALID",
                "provider grant directory contains an unexpected entry",
            )

        by_hash: dict[str, tuple[dict[str, Any], Path]] = {}
        sessions: set[str] = set()
        identities: set[tuple[str, str, str]] = set()
        expected_web_tools = list(token["execution_policy"]["allowed_tools"])
        for path in entries:
            grant = self._read_canonical(path, label="provider invocation grant")
            if set(grant) != _PROVIDER_GRANT_FIELDS:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider invocation grant has an unsupported shape",
                )
            if (
                grant.get("schema_version")
                != "live-provider-invocation-grant.v1"
                or grant.get("grant_sha256")
                != _unsigned_sha256(grant, "grant_sha256")
                or grant.get("campaign_id") != campaign.get("campaign_id")
                or grant.get("authorization_sha256")
                != authorization.get("authorization_sha256")
                or grant.get("stage_id") != stage.get("stage_id")
                or grant.get("stage_attempt_id") != token.get("attempt_id")
                or grant.get("requested_model") != "grok-4.6"
                or not isinstance(grant.get("issued_at"), str)
                or not grant["issued_at"].strip()
            ):
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider invocation grant binding/hash is invalid",
                )
            identity = {
                name: grant.get(name)
                for name in ("run_id", "attempt_id", "session_id")
            }
            if not all(
                isinstance(value, str) and value.strip()
                for value in identity.values()
            ):
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grant identity is incomplete",
                )
            try:
                canonical_session = str(uuid.UUID(str(identity["session_id"])))
            except (TypeError, ValueError) as exc:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grant session_id is not a UUID",
                ) from exc
            if canonical_session != identity["session_id"]:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grant session_id is not canonical",
                )
            tool_contract = grant.get("tool_contract")
            if tool_contract == "WEB":
                contract_valid = (
                    grant.get("allowed_tools") == expected_web_tools
                    and grant.get("frozen_corpus_sha256") is None
                    and grant.get("frozen_corpus_payload_sha256") is None
                )
            elif tool_contract == "NONE":
                contract_valid = (
                    stage.get("stage_id") == "PROFILE"
                    and grant.get("allowed_tools") == []
                    and _SHA256.fullmatch(
                        str(grant.get("frozen_corpus_sha256", ""))
                    )
                    is not None
                    and _SHA256.fullmatch(
                        str(grant.get("frozen_corpus_payload_sha256", ""))
                    )
                    is not None
                )
            else:
                contract_valid = False
            if not contract_valid:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grant changes the sealed tool/corpus contract",
                )
            grant_identity = (
                str(identity["run_id"]),
                str(identity["attempt_id"]),
                str(identity["session_id"]),
            )
            if grant_identity in identities or str(identity["session_id"]) in sessions:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grants repeat a physical invocation/session identity",
                )
            identities.add(grant_identity)
            sessions.add(str(identity["session_id"]))
            expected_name = "grant-" + sha256_bytes(canonical_json(identity))[:20] + ".json"
            if path.name != expected_name:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID",
                    "provider grant filename does not match its invocation identity",
                )
            digest = str(grant["grant_sha256"])
            if digest in by_hash:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_GRANT_INVALID", "provider grant hash repeats"
                )
            by_hash[digest] = (grant, path)

        maximum = stage.get("maximum_provider_sessions")
        if len(by_hash) < int(stage["minimum_provider_sessions"]) or (
            maximum is not None and len(by_hash) > int(maximum)
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_GRANT_INVALID",
                "provider grant count violates the sealed stage envelope",
            )

        self._verify_events(campaign_root)
        _, event_raw = _safe_existing_file(
            campaign_root / "events.v1.jsonl", label="campaign event journal"
        )
        authorized_events: list[dict[str, Any]] = []
        for index, line in enumerate(event_raw.splitlines(), start=1):
            event = _json_object(line, label=f"campaign event {index}")
            if event.get("event_type") != "PROVIDER_INVOCATION_AUTHORIZED":
                continue
            payload = event.get("payload")
            if not isinstance(payload, Mapping):
                raise LiveCampaignError(
                    "STAGE_PROVIDER_EVENT_MISMATCH",
                    "provider authorization event has no object payload",
                )
            if (
                payload.get("stage_id") == stage.get("stage_id")
                and payload.get("stage_attempt_id") == token.get("attempt_id")
            ):
                if set(payload) != _PROVIDER_AUTHORIZED_EVENT_FIELDS:
                    raise LiveCampaignError(
                        "STAGE_PROVIDER_EVENT_MISMATCH",
                        "provider authorization event has an unsupported shape",
                    )
                authorized_events.append(dict(payload))
        if len(authorized_events) != len(by_hash):
            raise LiveCampaignError(
                "STAGE_PROVIDER_EVENT_MISMATCH",
                "provider grants and authorization events differ in count",
            )
        ordered: list[tuple[dict[str, Any], Path]] = []
        observed_event_hashes: set[str] = set()
        for payload in authorized_events:
            digest = str(payload.get("grant_sha256", ""))
            if digest in observed_event_hashes or digest not in by_hash:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_EVENT_MISMATCH",
                    "provider authorization event is duplicated or has no grant",
                )
            grant, path = by_hash[digest]
            expected_payload = {
                name: grant[name]
                for name in (
                    "stage_id",
                    "stage_attempt_id",
                    "run_id",
                    "attempt_id",
                    "session_id",
                    "tool_contract",
                    "frozen_corpus_sha256",
                    "frozen_corpus_payload_sha256",
                    "grant_sha256",
                )
            }
            if payload != expected_payload:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_EVENT_MISMATCH",
                    "provider authorization event differs from its grant",
                )
            observed_event_hashes.add(digest)
            ordered.append((grant, path))
        if observed_event_hashes != set(by_hash):
            raise LiveCampaignError(
                "STAGE_PROVIDER_EVENT_MISMATCH",
                "a provider grant has no exact authorization event",
            )
        return ordered

    def _validate_provider_attempt_receipt(
        self,
        receipt: Mapping[str, Any],
        grant: Mapping[str, Any],
        grant_path: Path,
        counted_tools: Sequence[str],
    ) -> dict[str, int]:
        """Verify one successful provider call from retained bytes and trace."""

        # Provider imports are deliberately local: provider.py resolves the
        # campaign authorizer lazily, and this keeps that boundary acyclic.
        from .provider import (
            ProviderError,
            ProviderReceipt,
            ResourceEnvelope,
            _read_trace_documents,
            _require_session_binding,
            _resolved_model_from_trace,
            _tool_names_from_trace,
            _tool_receipts_from_trace,
            verify_grok_provider_preflight_receipt,
        )

        receipt_fields = {item.name for item in fields(ProviderReceipt)}
        required_receipt_fields = {
            item.name
            for item in fields(ProviderReceipt)
            if item.default is MISSING and item.default_factory is MISSING
        }
        observed = set(receipt)
        # Optional ProviderReceipt fields (defaults) may be absent on sealed
        # historical receipts; unknown keys and missing required fields still fail.
        if not required_receipt_fields <= observed <= receipt_fields:
            raise LiveCampaignError(
                "STAGE_PROVIDER_RECEIPT_INVALID",
                "provider receipt fields differ from ProviderReceipt",
            )
        exact_receipt = {
            "provider": "grok-cli",
            "requested_model": "grok-4.6",
            "expected_backend_model": "grok-4.6-build",
            "resolved_model": "grok-4.6",
            "observed_backend_model": "grok-4.6-build",
            "session_id": grant["session_id"],
            "attempt_id": grant["attempt_id"],
            "exit_code": 0,
            "tool_contract": grant["tool_contract"],
            "frozen_corpus_sha256": grant["frozen_corpus_sha256"],
            "frozen_corpus_payload_sha256": grant[
                "frozen_corpus_payload_sha256"
            ],
            "campaign_id": grant["campaign_id"],
            "authorization_sha256": grant["authorization_sha256"],
            "campaign_stage_id": grant["stage_id"],
            "authorization_grant_sha256": grant["grant_sha256"],
            "provider_call_count": 1,
            "termination_reason": "completed",
        }
        if any(receipt.get(name) != value for name, value in exact_receipt.items()):
            raise LiveCampaignError(
                "STAGE_PROVIDER_RECEIPT_MISMATCH",
                "provider receipt differs from its exact grant/model/session binding",
            )
        for digest_name in (
            "prompt_sha256",
            "schema_sha256",
            "command_sha256",
            "trace_sha256",
            "preflight_sha256",
            "stdout_sha256",
            "stderr_sha256",
            "terminal_sha256",
        ):
            if _SHA256.fullmatch(str(receipt.get(digest_name, ""))) is None:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_RECEIPT_INVALID",
                    f"provider receipt {digest_name} is not a SHA-256",
                )

        raw_paths = receipt.get("provider_artifact_paths")
        if not isinstance(raw_paths, Mapping) or set(raw_paths) != set(
            _PROVIDER_ARTIFACT_NAMES
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider receipt must enumerate exactly eleven attempt artifacts",
            )
        envelope = ResourceEnvelope()
        artifact_paths: dict[str, Path] = {}
        artifact_bytes: dict[str, bytes] = {}
        provider_dir: Path | None = None
        for kind, filename in _PROVIDER_ARTIFACT_NAMES.items():
            raw_path = raw_paths.get(kind)
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise LiveCampaignError(
                    "STAGE_PROVIDER_ARTIFACT_INVALID",
                    f"provider artifact path is missing for {kind}",
                )
            maximum = (
                envelope.max_trace_compressed_bytes
                if kind == "trace"
                else envelope.max_artifact_bytes
            )
            resolved, raw = _safe_existing_file(
                raw_path,
                label=f"provider {kind} artifact",
                maximum=maximum,
            )
            try:
                resolved.relative_to(self.root)
            except ValueError as exc:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_ARTIFACT_INVALID",
                    "provider artifact escapes the campaign archive",
                ) from exc
            if resolved.name != filename:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_ARTIFACT_INVALID",
                    f"provider artifact {kind} has an unexpected filename",
                )
            if provider_dir is None:
                provider_dir = resolved.parent
            elif provider_dir != resolved.parent:
                raise LiveCampaignError(
                    "STAGE_PROVIDER_ARTIFACT_INVALID",
                    "provider attempt artifacts do not share one physical directory",
                )
            artifact_paths[kind] = resolved
            artifact_bytes[kind] = raw
        if receipt.get("physical_attempt_slug") != provider_dir.name:
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider physical attempt slug differs from retained artifacts",
            )
        try:
            trace_path = Path(str(receipt.get("trace_path"))).expanduser().resolve(
                strict=True
            )
        except OSError as exc:
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider receipt trace path is missing",
            ) from exc
        if trace_path != artifact_paths["trace"]:
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider receipt trace path differs from its artifact map",
            )

        hash_bindings = {
            "prompt": "prompt_sha256",
            "schema": "schema_sha256",
            "command": "command_sha256",
            "stdout": "stdout_sha256",
            "stderr": "stderr_sha256",
            "terminal": "terminal_sha256",
            "trace": "trace_sha256",
        }
        for kind, receipt_field in hash_bindings.items():
            if sha256_bytes(artifact_bytes[kind]) != receipt.get(receipt_field):
                raise LiveCampaignError(
                    "STAGE_PROVIDER_ARTIFACT_INVALID",
                    f"provider {kind} bytes differ from the provider receipt",
                )

        preflight = _json_object(
            artifact_bytes["preflight"], label="provider preflight artifact"
        )
        try:
            verify_grok_provider_preflight_receipt(preflight)
        except ProviderError as exc:
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                f"provider preflight failed independent validation: {exc.code}",
            ) from exc
        if (
            artifact_bytes["preflight"] != canonical_json(preflight)
            or preflight.get("sha256") != receipt.get("preflight_sha256")
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider preflight bytes/model/tools are not exact",
            )

        authorization = _json_object(
            artifact_bytes["authorization"],
            label="provider authorization artifact",
        )
        grant_relative = grant_path.resolve().relative_to(self.root).as_posix()
        expected_authorization = {
            name: grant[name]
            for name in (
                "campaign_id",
                "authorization_sha256",
                "stage_id",
                "run_id",
                "attempt_id",
                "session_id",
                "requested_model",
                "tool_contract",
                "allowed_tools",
                "frozen_corpus_sha256",
                "frozen_corpus_payload_sha256",
            )
        }
        expected_authorization.update(
            {
                "authorization_grant_path": grant_relative,
                "authorization_grant_sha256": grant["grant_sha256"],
            }
        )
        if (
            set(authorization) != _PROVIDER_AUTHORIZATION_FIELDS
            or artifact_bytes["authorization"] != canonical_json(authorization)
            or authorization != expected_authorization
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider authorization bytes differ from the exact grant",
            )

        session_binding = _json_object(
            artifact_bytes["session_binding"],
            label="provider session binding artifact",
        )
        expected_session_binding = {
            name: grant[name]
            for name in (
                "run_id",
                "attempt_id",
                "session_id",
                "tool_contract",
                "frozen_corpus_sha256",
                "frozen_corpus_payload_sha256",
            )
        }
        if (
            set(session_binding) != _PROVIDER_SESSION_BINDING_FIELDS
            or type(session_binding.get("resume")) is not bool
            or artifact_bytes["session_binding"] != canonical_json(session_binding)
            or any(
                session_binding.get(name) != value
                for name, value in expected_session_binding.items()
            )
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider session-binding bytes differ from the exact grant",
            )

        archived_receipt = _json_object(
            artifact_bytes["receipt"], label="provider receipt artifact"
        )
        if (
            artifact_bytes["receipt"] != canonical_json(archived_receipt)
            or archived_receipt != dict(receipt)
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider receipt artifact differs from retained stage evidence",
            )
        terminal = _json_object(
            artifact_bytes["terminal"], label="provider terminal artifact"
        )
        terminal_usage = terminal.get("usage")
        if (
            artifact_bytes["terminal"] != canonical_json(terminal)
            or terminal.get("state") != "completed"
            or terminal.get("exit_code") != 0
            or terminal.get("stdout_sha256") != receipt.get("stdout_sha256")
            or terminal.get("stderr_sha256") != receipt.get("stderr_sha256")
            or terminal.get("trace_sha256") != receipt.get("trace_sha256")
            or terminal.get("duration_ms") != receipt.get("duration_ms")
            or terminal.get("watchdog_timeout_seconds")
            != receipt.get("watchdog_timeout_seconds")
            or terminal.get("telemetry_source") != receipt.get("telemetry_source")
            or terminal.get("usage_missing_reason")
            != receipt.get("usage_missing_reason")
            or terminal.get("finished_at") != receipt.get("finished_at")
            or not isinstance(terminal_usage, Mapping)
            or any(
                terminal_usage.get(name) != receipt.get(name)
                for name in ("input_tokens", "output_tokens", "total_tokens", "cost")
            )
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ARTIFACT_INVALID",
                "provider terminal bytes differ from the successful receipt",
            )

        try:
            documents = _read_trace_documents(
                artifact_bytes["trace"], envelope=envelope
            )
            _require_session_binding(documents, str(grant["session_id"]))
            observed_backend = _resolved_model_from_trace(documents)
            paper_search_search_allowed = grant["tool_contract"] == "WEB"
            trace_tool_names = sorted(
                _tool_names_from_trace(
                    documents,
                    paper_search_search_allowed=paper_search_search_allowed,
                )
            )
            trace_tool_receipts = _tool_receipts_from_trace(
                documents,
                paper_search_search_allowed=paper_search_search_allowed,
            )
        except ProviderError as exc:
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                f"provider trace failed independent validation: {exc.code}",
            ) from exc
        if observed_backend != "grok-4.6-build":
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                "provider trace resolves a different backend model",
            )
        # The grant's own tool list is the contract, so a campaign sealed under
        # web-tools.v1 still stops if its trace shows a tool only v2 grants.
        allowed_tools = (
            {str(item) for item in grant.get("allowed_tools") or ()}
            if grant["tool_contract"] == "WEB"
            else set()
        )
        if set(trace_tool_names) - allowed_tools or (
            grant["tool_contract"] == "NONE"
            and (trace_tool_names or trace_tool_receipts)
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                "provider trace violates its exact tool contract",
            )
        if receipt.get("tool_names") != trace_tool_names:
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                "provider receipt tool names differ from the trace",
            )
        raw_receipt_rows = receipt.get("tool_receipts")
        if not isinstance(raw_receipt_rows, list) or any(
            not isinstance(row, Mapping) for row in raw_receipt_rows
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                "provider receipt tool rows are invalid",
            )
        receipt_rows: dict[str, Mapping[str, Any]] = {}
        allowed_row_fields = {
            "call_id",
            "tool_name",
            "arguments_sha256",
            "query",
            "result_sha256",
            "status",
            "started_at",
            "finished_at",
            "artifact_sha256",
            "artifact_source_id",
            "artifact_payload_kind",
            "raw_http_response_verified",
            "artifact_fetch_error",
        }
        for row in raw_receipt_rows:
            call_id = row.get("call_id")
            if (
                not isinstance(call_id, str)
                or not call_id
                or call_id in receipt_rows
                or not set(row) <= allowed_row_fields
            ):
                raise LiveCampaignError(
                    "STAGE_PROVIDER_TRACE_INVALID",
                    "provider receipt tool call identities are invalid",
                )
            receipt_rows[call_id] = row
        trace_rows = {str(row["call_id"]): row for row in trace_tool_receipts}
        if set(receipt_rows) != set(trace_rows) or any(
            any(receipt_rows[call_id].get(name) != value for name, value in trace_row.items())
            for call_id, trace_row in trace_rows.items()
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_TRACE_INVALID",
                "provider receipt tool calls differ from independently parsed trace records",
            )
        counts = {tool: 0 for tool in counted_tools}
        for row in trace_tool_receipts:
            counts[str(row["tool_name"])] += 1
        return counts

    def _validate_pass_provider_evidence(
        self,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        stage: Mapping[str, Any],
        token: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Derive PASS accounting from grants plus retained receipt/trace bytes."""

        campaign_root = self._campaign_root(str(campaign["campaign_id"]))
        grants = self._stage_invocation_grants(
            campaign_root, campaign, authorization, stage, token
        )
        retained = self._stage_provider_receipts(result["evidence"])
        grant_hashes = {str(grant["grant_sha256"]) for grant, _ in grants}
        if set(retained) != grant_hashes:
            missing = sorted(grant_hashes - set(retained))
            unexpected = sorted(set(retained) - grant_hashes)
            raise LiveCampaignError(
                "STAGE_PROVIDER_RECEIPT_MISMATCH",
                "retained receipt/grant sets differ "
                f"(missing={missing}, unexpected={unexpected})",
            )
        from .provider import WEB_TOOL_ACCOUNTING_ORDER

        # Accounting enumerates exactly the tools this campaign's policy grants,
        # in a fixed order, so a web-tools.v1 stage receipt keeps its two rows.
        granted = {str(item) for item in token["execution_policy"]["allowed_tools"]}
        counted_tools = tuple(
            tool for tool in WEB_TOOL_ACCOUNTING_ORDER if tool in granted
        )
        counts = {tool: 0 for tool in counted_tools}
        sessions: list[str] = []
        run_ids: list[str] = []
        for grant, grant_path in grants:
            derived = self._validate_provider_attempt_receipt(
                retained[str(grant["grant_sha256"])], grant, grant_path, counted_tools
            )
            for tool in counts:
                counts[tool] += int(derived[tool])
            sessions.append(str(grant["session_id"]))
            run_id = str(grant["run_id"])
            if run_id not in run_ids:
                run_ids.append(run_id)
        reported_sessions = result.get("session_ids")
        if (
            not isinstance(reported_sessions, list)
            or len(reported_sessions) != len(set(reported_sessions))
            or set(reported_sessions) != set(sessions)
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ACCOUNTING_MISMATCH",
                "reported stage sessions differ from authorized traced sessions",
            )
        reported_tools = result.get("tool_receipts")
        if (
            not isinstance(reported_tools, list)
            or any(
                not isinstance(row, Mapping)
                or set(row) != {"tool", "call_count"}
                or row.get("tool") not in counts
                or not isinstance(row.get("call_count"), int)
                or isinstance(row.get("call_count"), bool)
                or int(row["call_count"]) < 0
                for row in reported_tools
            )
            or len(reported_tools) != len(counts)
            or len({str(row["tool"]) for row in reported_tools}) != len(counts)
            or {
                str(row["tool"]): int(row["call_count"])
                for row in reported_tools
            }
            != counts
        ):
            raise LiveCampaignError(
                "STAGE_PROVIDER_ACCOUNTING_MISMATCH",
                "reported stage tool counts differ from independently parsed traces",
            )
        self._validate_pass_run_seals(stage, run_ids, result["evidence"])
        return {
            "session_ids": sessions,
            "run_ids": run_ids,
            "tool_receipts": [
                {"tool": tool, "call_count": counts[tool]} for tool in counted_tools
            ],
        }

    def verify(
        self, campaign_id: str, *, runtime_wheel_sha256: str | None = None
    ) -> dict[str, Any]:
        campaign_root, campaign, authorization, state = self._load_core(campaign_id)
        self._verify_external_alignment(campaign_root, campaign, authorization)
        self._verify_runtime(campaign, authorization, runtime_wheel_sha256)
        manifest_raw = (campaign_root / "manifest.v1.json").read_bytes()
        artifact = authorization["manifest_artifact"]
        if artifact != {
            "path": "manifest.v1.json",
            "sha256": sha256_bytes(manifest_raw),
            "size": len(manifest_raw),
        }:
            raise LiveCampaignError("CAMPAIGN_MANIFEST_BINDING_STALE", "manifest artifact drifted")
        event_count = self._verify_events(campaign_root)
        preflight_path = campaign_root / "preflight" / "receipt.v1.json"
        if state["preflight_status"] == "PASS":
            preflight = self._read_canonical(preflight_path, label="campaign preflight receipt")
            _validate_schema(preflight, "live-campaign-preflight.v1.schema.json")
            if preflight["receipt_sha256"] != preflight_receipt_sha256(preflight):
                raise LiveCampaignError("PREFLIGHT_HASH_MISMATCH", "preflight receipt hash mismatch")
            for reference in preflight["evidence"]:
                self._verify_artifact_ref(reference)
        elif preflight_path.exists():
            preflight = self._read_canonical(preflight_path, label="campaign preflight receipt")
            _validate_schema(preflight, "live-campaign-preflight.v1.schema.json")
            if preflight["status"] != state["preflight_status"]:
                raise LiveCampaignError("PREFLIGHT_STATE_MISMATCH", "preflight status differs")
        completed: dict[str, str] = {}
        for stage_id in STAGE_ORDER:
            stage_state = state["stages"][stage_id]
            receipt_path = stage_state["receipt_path"]
            if stage_state["status"] in TERMINAL_STAGE_STATUSES:
                if not isinstance(receipt_path, str):
                    raise LiveCampaignError("STAGE_RECEIPT_MISSING", f"{stage_id} has no receipt")
                stage = self._stage(campaign, stage_id)
                stored_receipt_path = campaign_root.joinpath(
                    *PurePosixPath(receipt_path).parts
                )
                receipt = self._read_canonical(
                    stored_receipt_path, label=f"{stage_id} receipt"
                )
                _validate_schema(receipt, "live-campaign-stage-receipt.v1.schema.json")
                if receipt["receipt_sha256"] != stage_receipt_sha256(receipt):
                    raise LiveCampaignError("STAGE_RECEIPT_HASH_MISMATCH", stage_id)
                if receipt["status"] != stage_state["status"]:
                    raise LiveCampaignError("STAGE_STATE_MISMATCH", stage_id)
                attempt_dir = self._attempt_directory(
                    campaign_root, stage_id, str(receipt["attempt_id"])
                )
                expected_receipt_path = attempt_dir / "receipt.v1.json"
                if stored_receipt_path.resolve() != expected_receipt_path.resolve():
                    raise LiveCampaignError(
                        "STAGE_RECEIPT_BINDING_MISMATCH",
                        f"{stage_id} receipt is outside its physical attempt",
                    )
                token = self._read_canonical(
                    attempt_dir / "token.v1.json", label=f"{stage_id} attempt token"
                )
                _validate_schema(token, "live-campaign-attempt-token.v1.schema.json")
                if token["token_sha256"] != attempt_token_sha256(token):
                    raise LiveCampaignError(
                        "ATTEMPT_TOKEN_HASH_MISMATCH", f"{stage_id} token hash mismatch"
                    )
                exact_bindings = {
                    "campaign_id": campaign["campaign_id"],
                    "campaign_sha256": campaign["campaign_sha256"],
                    "authorization_sha256": authorization["authorization_sha256"],
                    "stage_id": stage_id,
                    "stage_sha256": stage_sha256(stage),
                    "attempt_id": token["attempt_id"],
                    "attempt_token_sha256": token["token_sha256"],
                    "idempotency_key": token["idempotency_key"],
                    "requested_model": "grok-4.6",
                }
                if any(
                    receipt.get(name) != value
                    for name, value in exact_bindings.items()
                ):
                    raise LiveCampaignError(
                        "STAGE_RECEIPT_BINDING_MISMATCH",
                        f"{stage_id} receipt differs from campaign/stage/token",
                    )
                for reference in receipt["evidence"]:
                    self._verify_artifact_ref(reference)
                if receipt["status"] == "PASS":
                    accounting = self._validate_pass_provider_evidence(
                        campaign, authorization, stage, token, receipt
                    )
                    if any(
                        receipt.get(name) != accounting[name]
                        for name in ("tool_receipts", "session_ids", "run_ids")
                    ):
                        raise LiveCampaignError(
                            "STAGE_PROVIDER_ACCOUNTING_MISMATCH",
                            f"{stage_id} receipt accounting is not derived from grants/traces",
                        )
                completed[stage_id] = receipt["status"]
        self._verify_stage_progressions(
            campaign_root, campaign, authorization, state
        )
        return {
            "verified": True,
            "status": state["campaign_status"],
            "campaign_id": campaign_id,
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "archive_root": str(self.root),
            "preflight_status": state["preflight_status"],
            "stage_statuses": {stage_id: state["stages"][stage_id]["status"] for stage_id in STAGE_ORDER},
            "terminal_stages": completed,
            "event_count": event_count,
        }

    def status(self, campaign_id: str) -> dict[str, Any]:
        return self.verify(campaign_id)

    def authorize_next_stage(
        self,
        campaign_id: str,
        stage_id: str,
        *,
        owner_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Seal one explicit owner progression after all prior stages pass.

        Preparing the production outcome alignment grants only C0.  Each later
        stage needs this separate immutable record, so a generic execute flag
        cannot silently advance the campaign immediately after a PASS.
        """

        self.verify(campaign_id)
        campaign_root, campaign, authorization, state = self._load_core(campaign_id)
        stage = self._stage(campaign, stage_id)
        if owner_id != authorization["owner_id"]:
            raise LiveCampaignError(
                "STAGE_PROGRESSION_OWNER_MISMATCH",
                "stage progression owner differs from the trusted campaign owner",
            )
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > 256
        ):
            raise LiveCampaignError(
                "INVALID_IDEMPOTENCY_KEY",
                "stage progression idempotency key is required",
            )
        if stage_id in authorization["authorized_stage_ids"]:
            raise LiveCampaignError(
                "STAGE_ALREADY_AUTHORIZED",
                f"{stage_id} is already authorized by the prepared alignment",
            )
        existing = self._read_stage_progression(
            campaign_root, campaign, authorization, state, stage
        )
        if existing is not None:
            if existing["idempotency_key"] != idempotency_key:
                raise LiveCampaignError(
                    "STAGE_PROGRESSION_IDEMPOTENCY_CONFLICT",
                    f"{stage_id} progression already used another key",
                )
            return existing

        self._require_current_active_alignment(campaign, authorization)
        if state["preflight_status"] != "PASS":
            raise LiveCampaignError(
                "LIVE_PREFLIGHT_REQUIRED", "clean preflight PASS is required"
            )
        if state["stages"][stage_id]["status"] != "PENDING":
            raise LiveCampaignError(
                "CAMPAIGN_STAGE_NOT_PENDING", f"{stage_id} is not pending"
            )
        stage_index = STAGE_ORDER.index(stage_id)
        for prior in STAGE_ORDER[:stage_index]:
            if state["stages"][prior]["status"] != "PASS":
                raise LiveCampaignError(
                    "STAGE_PROGRESSION_RECONCILIATION_REQUIRED",
                    f"{prior} must have a verified PASS before authorizing {stage_id}",
                )
        dependency_receipts = self._dependency_receipt_bindings(
            campaign_root, state, stage
        )
        progression: dict[str, Any] = {
            "schema_version": STAGE_PROGRESSION_SCHEMA_VERSION,
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "stage_id": stage_id,
            "stage_sha256": stage_sha256(stage),
            "owner_id": authorization["owner_id"],
            "decision": "AUTHORIZE_NEXT_STAGE_AFTER_OWNER_RECONCILIATION",
            "dependency_receipts": dependency_receipts,
            "idempotency_key": idempotency_key,
            "created_at": utc_now(),
        }
        progression["progression_sha256"] = stage_progression_sha256(progression)
        path = self._progression_path(campaign_root, stage_id)
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            state = self._load_state(campaign_root)
            existing = self._read_stage_progression(
                campaign_root, campaign, authorization, state, stage
            )
            if existing is not None:
                replay = deepcopy(progression)
                replay["created_at"] = existing["created_at"]
                replay["progression_sha256"] = stage_progression_sha256(replay)
                if existing != replay:
                    raise LiveCampaignError(
                        "STAGE_PROGRESSION_IDEMPOTENCY_CONFLICT",
                        f"{stage_id} progression replay differs",
                    )
                return existing
            # Recheck the entire order under the campaign fence before publish.
            for prior in STAGE_ORDER[:stage_index]:
                if state["stages"][prior]["status"] != "PASS":
                    raise LiveCampaignError(
                        "STAGE_PROGRESSION_RECONCILIATION_REQUIRED",
                        f"{prior} changed before {stage_id} authorization",
                    )
            path.parent.mkdir(parents=True, exist_ok=True)
            self._write_once(path, progression)
            self._append_event(
                campaign_root,
                "STAGE_PROGRESSION_AUTHORIZED",
                {
                    "stage_id": stage_id,
                    "owner_id": authorization["owner_id"],
                    "progression_sha256": progression["progression_sha256"],
                },
            )
        return progression

    def authorize_provider_invocation(
        self,
        invocation: Any,
        *,
        token_path: str | os.PathLike[str] | None = None,
    ) -> dict[str, Any]:
        """Authorize one physical provider invocation from a trusted token.

        ``token_path`` is normally supplied through the stage context.  The
        environment fallback exists for detached supervisors and remains
        trusted process configuration, never request/model input.
        """

        selected = token_path or os.environ.get("RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN")
        if not selected:
            raise LiveCampaignError(
                "LIVE_CAMPAIGN_TOKEN_REQUIRED",
                live_campaign_token_required_message(
                    "a stage-scoped live attempt token is required for this campaign authorize call"
                ),
            )
        authorizer = LiveCampaignAttemptAuthorizer(selected)
        if authorizer.root != self.root:
            raise LiveCampaignError(
                "ATTEMPT_TOKEN_ARCHIVE_MISMATCH",
                "attempt token belongs to another canonical archive root",
            )
        return authorizer(invocation)

    def run_preflight(
        self,
        campaign_id: str,
        *,
        idempotency_key: str,
        checker: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]],
    ) -> dict[str, Any]:
        campaign_root, campaign, authorization, state = self._load_core(campaign_id)
        self.verify(campaign_id)
        receipt_path = campaign_root / "preflight" / "receipt.v1.json"
        if receipt_path.exists():
            receipt = self._read_canonical(receipt_path, label="campaign preflight receipt")
            if receipt.get("idempotency_key") != idempotency_key:
                raise LiveCampaignError("PREFLIGHT_IDEMPOTENCY_CONFLICT", "preflight already used another key")
            return receipt
        if state["preflight_status"] != "PENDING":
            raise LiveCampaignError("PREFLIGHT_STATE_INVALID", "preflight is not pending")
        try:
            raw_result = checker(deepcopy(campaign), deepcopy(authorization))
        except Exception as exc:
            raise LiveCampaignError("PREFLIGHT_CHECK_FAILED", str(exc)) from exc
        if not isinstance(raw_result, Mapping):
            raise LiveCampaignError("PREFLIGHT_RESULT_INVALID", "preflight checker must return an object")
        result = deepcopy(dict(raw_result))
        evidence_payloads = result.pop("evidence_payloads", None)
        if not isinstance(evidence_payloads, list) or not evidence_payloads:
            raise LiveCampaignError("PREFLIGHT_EVIDENCE_REQUIRED", "preflight requires retained evidence payloads")
        isolation = result.get("isolation")
        web_tools = result.get("web_tools")
        offline_judges = result.get("offline_judges")
        clean_lists = (
            "active_instructions",
            "active_hooks",
            "active_plugins",
            "active_mcps",
            "active_lsps",
            "active_skills",
            "active_agents",
        )
        gates_pass = (
            result.get("provider_calls") == 0
            and result.get("requested_model_available") is True
            and isinstance(isolation, Mapping)
            and isolation.get("clean") is True
            and all(isolation.get(name) == [] for name in clean_lists)
            and isinstance(web_tools, Mapping)
            and web_tools.get("web_search_available") is True
            and web_tools.get("web_fetch_available") is True
            and isinstance(offline_judges, list)
            and len(offline_judges) == 2
            and [item.get("judge_id") for item in offline_judges if isinstance(item, Mapping)]
            == ["codex-offline-judge", "claude-offline-judge"]
            and all(item.get("available") is True for item in offline_judges)
            and offline_judges[0].get("requested_model") == "provider_default_current"
            and offline_judges[0].get("reasoning_effort") == "provider_default"
            and offline_judges[1].get("requested_model") == "fable"
            and offline_judges[1].get("reasoning_effort") == "high"
            and all(
                (
                    (
                        isinstance(item.get("resolved_model"), str)
                        and item["resolved_model"].strip()
                        and item.get("resolution_state") == "AVAILABLE_AT_PREFLIGHT"
                    )
                    or (
                        item.get("resolved_model") is None
                        and item.get("resolution_state") == "REQUIRED_AT_FIRST_CALL"
                    )
                )
                and item.get("tools") == []
                and item.get("web") is False
                for item in offline_judges
            )
        )
        claimed_status = result.get("status")
        if claimed_status not in {"PASS", "BLOCKED"}:
            raise LiveCampaignError("PREFLIGHT_RESULT_INVALID", "preflight status must be PASS or BLOCKED")
        if claimed_status == "PASS" and not gates_pass:
            raise LiveCampaignError("PREFLIGHT_FALSE_PASS", "preflight claimed PASS while a hard gate failed")
        evidence_dir = campaign_root / "preflight" / "evidence"
        references: list[dict[str, Any]] = []
        for index, payload in enumerate(evidence_payloads):
            if not isinstance(payload, Mapping) or set(payload) != {"name", "content"}:
                raise LiveCampaignError("PREFLIGHT_EVIDENCE_INVALID", "evidence payload shape is invalid")
            name = str(payload["name"])
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "-", name).strip(".-")
            if not safe_name:
                raise LiveCampaignError("PREFLIGHT_EVIDENCE_INVALID", "evidence name is invalid")
            content_value = payload["content"]
            if isinstance(content_value, str):
                content = content_value.encode("utf-8")
            else:
                content = canonical_json(content_value) + b"\n"
            path = evidence_dir / f"{index:02d}-{safe_name}"
            if path.exists():
                raise LiveCampaignError("PREFLIGHT_EVIDENCE_COLLISION", str(path))
            atomic_write(path, content)
            references.append(self._artifact_ref(path))
        receipt: dict[str, Any] = {
            "schema_version": PREFLIGHT_SCHEMA_VERSION,
            "campaign_id": campaign_id,
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "status": "PASS" if gates_pass and claimed_status == "PASS" else "BLOCKED",
            "provider_calls": result.get("provider_calls"),
            "requested_model_available": result.get("requested_model_available"),
            "isolation": isolation,
            "web_tools": web_tools,
            "offline_judges": offline_judges,
            "evidence": references,
            "reasons": list(result.get("reasons", [])),
            "idempotency_key": idempotency_key,
            "created_at": utc_now(),
        }
        receipt["receipt_sha256"] = preflight_receipt_sha256(receipt)
        _validate_schema(receipt, "live-campaign-preflight.v1.schema.json")
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            self._write_once(receipt_path, receipt)
            state = self._load_state(campaign_root)
            state["preflight_status"] = receipt["status"]
            state["campaign_status"] = "PREPARED" if receipt["status"] == "PASS" else "BLOCKED"
            state["revision"] += 1
            state["updated_at"] = utc_now()
            self._write_state(campaign_root, state)
            self._append_event(
                campaign_root,
                "PREFLIGHT_RECORDED",
                {"status": receipt["status"], "receipt_sha256": receipt["receipt_sha256"]},
            )
        return receipt

    def dry_run_stage(self, campaign_id: str, stage_id: str) -> dict[str, Any]:
        verification = self.verify(campaign_id)
        campaign_root, campaign, authorization, state = self._load_core(campaign_id)
        stage = self._stage(campaign, stage_id)
        reasons: list[str] = []
        try:
            self._require_current_active_alignment(campaign, authorization)
        except LiveCampaignError as exc:
            reasons.append(exc.code)
        if state["preflight_status"] != "PASS":
            reasons.append("PREFLIGHT_NOT_PASS")
        if state["stages"][stage_id]["status"] != "PENDING":
            reasons.append("STAGE_NOT_PENDING")
        for dependency in stage["depends_on"]:
            if state["stages"][dependency]["status"] != "PASS":
                reasons.append(f"DEPENDENCY_NOT_PASS:{dependency}")
        if not self._stage_is_authorized(
            campaign_root, campaign, authorization, state, stage
        ):
            reasons.append("STAGE_NOT_AUTHORIZED")
        return {
            "operation": "dry-run",
            "would_execute": not reasons,
            "provider_calls": 0,
            "campaign_id": campaign_id,
            "stage_id": stage_id,
            "stage_sha256": stage_sha256(stage),
            "authorization_sha256": authorization["authorization_sha256"],
            "reasons": reasons,
            "verification": verification,
        }

    def _issue_attempt_token(
        self,
        campaign_root: Path,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        state: dict[str, Any],
        stage: Mapping[str, Any],
        idempotency_key: str,
    ) -> tuple[dict[str, Any], Path]:
        stage_id = stage["stage_id"]
        self._require_current_active_alignment(campaign, authorization)
        if state["preflight_status"] != "PASS":
            raise LiveCampaignError("LIVE_PREFLIGHT_REQUIRED", "clean preflight PASS is required")
        if state["stages"][stage_id]["status"] != "PENDING":
            raise LiveCampaignError("CAMPAIGN_STAGE_NOT_PENDING", f"{stage_id} is not pending")
        for dependency in stage["depends_on"]:
            if state["stages"][dependency]["status"] != "PASS":
                raise LiveCampaignError("CAMPAIGN_DEPENDENCY_NOT_PASS", f"{dependency} has not passed")
        if not self._stage_is_authorized(
            campaign_root, campaign, authorization, state, stage
        ):
            raise LiveCampaignError(
                "STAGE_NOT_AUTHORIZED",
                f"{stage_id} requires a new owner-bound progression record",
            )
        attempt_id = "attempt_" + sha256_bytes(
            canonical_json(
                {
                    "campaign_sha256": campaign["campaign_sha256"],
                    "stage_sha256": stage_sha256(stage),
                    "idempotency_key": idempotency_key,
                }
            )
        )[:32]
        preflight = self._read_canonical(
            campaign_root / "preflight" / "receipt.v1.json", label="campaign preflight receipt"
        )
        token: dict[str, Any] = {
            "schema_version": ATTEMPT_TOKEN_SCHEMA_VERSION,
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "preflight_receipt_sha256": preflight["receipt_sha256"],
            "stage_id": stage_id,
            "stage_sha256": stage_sha256(stage),
            "attempt_id": attempt_id,
            "idempotency_key": idempotency_key,
            "execution_policy": deepcopy(authorization["execution_policy"]),
            "minimum_provider_sessions": stage["minimum_provider_sessions"],
            "maximum_provider_sessions": stage["maximum_provider_sessions"],
            "issued_at": utc_now(),
        }
        token["token_sha256"] = attempt_token_sha256(token)
        _validate_schema(token, "live-campaign-attempt-token.v1.schema.json")
        token_path = (
            campaign_root
            / "stages"
            / stage_id
            / "attempts"
            / ("attempt-" + attempt_id.removeprefix("attempt_")[:20])
            / "token.v1.json"
        )
        self._write_once(token_path, token)
        state["stages"][stage_id] = {
            "status": "RUNNING",
            "attempt_id": attempt_id,
            "receipt_path": None,
        }
        state["campaign_status"] = "RUNNING"
        state["revision"] += 1
        state["updated_at"] = utc_now()
        self._write_state(campaign_root, state)
        self._append_event(
            campaign_root,
            "STAGE_ATTEMPT_ISSUED",
            {
                "stage_id": stage_id,
                "attempt_id": attempt_id,
                "token_sha256": token["token_sha256"],
            },
        )
        return token, token_path

    def execute_stage(
        self,
        campaign_id: str,
        stage_id: str,
        *,
        idempotency_key: str,
        executor: Callable[[LiveStageContext], Mapping[str, Any]],
    ) -> dict[str, Any]:
        self.verify(campaign_id)
        campaign_root, campaign, authorization, state = self._load_core(campaign_id)
        stage = self._stage(campaign, stage_id)
        existing = state["stages"][stage_id]
        if existing["status"] in TERMINAL_STAGE_STATUSES:
            receipt = self._read_canonical(
                campaign_root.joinpath(*PurePosixPath(existing["receipt_path"]).parts),
                label=f"{stage_id} receipt",
            )
            if receipt["idempotency_key"] != idempotency_key:
                raise LiveCampaignError("STAGE_IDEMPOTENCY_CONFLICT", "stage already used another key")
            return receipt
        if existing["status"] == "RUNNING":
            raise LiveCampaignError(
                "STAGE_ATTEMPT_RECONCILIATION_REQUIRED",
                "an attempt token already exists; reconcile it before any retry",
            )
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            state = self._load_state(campaign_root)
            token, token_path = self._issue_attempt_token(
                campaign_root, campaign, authorization, state, stage, idempotency_key
            )
        context = LiveStageContext(
            root=self.root,
            campaign=deepcopy(campaign),
            authorization=deepcopy(authorization),
            stage=deepcopy(stage),
            attempt_token=deepcopy(token),
            attempt_token_path=token_path,
        )
        started_at = utc_now()
        try:
            raw_result = executor(context)
            if not isinstance(raw_result, Mapping):
                raise LiveCampaignError("STAGE_RESULT_INVALID", "stage executor must return an object")
            result = deepcopy(dict(raw_result))
        except Exception as exc:
            result = {
                "status": "BLOCKED",
                "provider_invocation_state": "AMBIGUOUS",
                "resolved_model": None,
                "observed_backend_model": None,
                "trace_integrity": None,
                "tool_receipts": [],
                "session_ids": [],
                "run_ids": [],
                "evidence": [],
                "criteria": [
                    {"criterion_id": item["criterion_id"], "passed": False, "evidence_paths": []}
                    for item in stage["acceptance_criteria"]
                ],
                "summary": f"Stage executor ended ambiguously: {type(exc).__name__}",
                "failure_code": str(getattr(exc, "code", "STAGE_EXECUTION_AMBIGUOUS")),
            }
        receipt = self._normalize_stage_receipt(
            campaign,
            authorization,
            stage,
            token,
            result,
            started_at=started_at,
        )
        receipt_path = token_path.parent / "receipt.v1.json"
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            self._write_once(receipt_path, receipt)
            state = self._load_state(campaign_root)
            current = state["stages"][stage_id]
            if current["status"] != "RUNNING" or current["attempt_id"] != token["attempt_id"]:
                raise LiveCampaignError("CAMPAIGN_FENCING_CONFLICT", "stage attempt lost ownership")
            state["stages"][stage_id] = {
                "status": receipt["status"],
                "attempt_id": token["attempt_id"],
                "receipt_path": receipt_path.relative_to(campaign_root).as_posix(),
            }
            if receipt["status"] != "PASS":
                state["campaign_status"] = receipt["status"]
            elif stage_id == "C3":
                state["campaign_status"] = "PASS"
            else:
                state["campaign_status"] = "RUNNING"
            state["revision"] += 1
            state["updated_at"] = utc_now()
            self._write_state(campaign_root, state)
            self._append_event(
                campaign_root,
                "STAGE_TERMINATED",
                {
                    "stage_id": stage_id,
                    "attempt_id": token["attempt_id"],
                    "status": receipt["status"],
                    "receipt_sha256": receipt["receipt_sha256"],
                },
            )
        return receipt

    def _normalize_stage_receipt(
        self,
        campaign: Mapping[str, Any],
        authorization: Mapping[str, Any],
        stage: Mapping[str, Any],
        token: Mapping[str, Any],
        result: Mapping[str, Any],
        *,
        started_at: str,
    ) -> dict[str, Any]:
        required_result = {
            "status",
            "provider_invocation_state",
            "resolved_model",
            "observed_backend_model",
            "trace_integrity",
            "tool_receipts",
            "session_ids",
            "run_ids",
            "evidence",
            "criteria",
            "summary",
            "failure_code",
        }
        if set(result) != required_result:
            raise LiveCampaignError(
                "STAGE_RESULT_INVALID", "stage result fields differ from the frozen receipt body"
            )
        status = result["status"]
        if status not in stage["allowed_terminal_statuses"]:
            raise LiveCampaignError("STAGE_STATUS_NOT_ALLOWED", f"{stage['stage_id']} cannot end as {status}")
        evidence = result["evidence"]
        if not isinstance(evidence, list):
            raise LiveCampaignError("STAGE_EVIDENCE_INVALID", "stage evidence must be an array")
        for reference in evidence:
            if not isinstance(reference, Mapping):
                raise LiveCampaignError("STAGE_EVIDENCE_INVALID", "stage evidence reference must be an object")
            self._verify_artifact_ref(reference)
        criterion_ids = [item["criterion_id"] for item in stage["acceptance_criteria"]]
        criteria = result["criteria"]
        if not isinstance(criteria, list) or [item.get("criterion_id") for item in criteria if isinstance(item, Mapping)] != criterion_ids:
            raise LiveCampaignError("STAGE_CRITERIA_INVALID", "stage criteria must match the sealed order exactly")
        evidence_paths = {reference["path"] for reference in evidence}
        for criterion in criteria:
            paths = criterion.get("evidence_paths")
            if not isinstance(criterion.get("passed"), bool) or not isinstance(paths, list):
                raise LiveCampaignError("STAGE_CRITERIA_INVALID", "criterion result shape is invalid")
            if not set(paths) <= evidence_paths:
                raise LiveCampaignError("STAGE_CRITERIA_INVALID", "criterion cites unretained evidence")
        sessions = result["session_ids"]
        if not isinstance(sessions, list) or len(sessions) != len(set(sessions)):
            raise LiveCampaignError("STAGE_SESSIONS_INVALID", "session IDs must be a unique array")
        canonical_tool_receipts = result["tool_receipts"]
        canonical_run_ids = result["run_ids"]
        maximum = stage["maximum_provider_sessions"]
        if status == "PASS":
            accounting = self._validate_pass_provider_evidence(
                campaign, authorization, stage, token, result
            )
            sessions = accounting["session_ids"]
            canonical_tool_receipts = accounting["tool_receipts"]
            canonical_run_ids = accounting["run_ids"]
            if result["provider_invocation_state"] != "INVOKED":
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS requires an observed provider invocation")
            if result["resolved_model"] != "grok-4.6" or result["observed_backend_model"] != "grok-4.6-build":
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS requires exact model/backend trace")
            if result["trace_integrity"] is not True:
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS requires trace integrity")
            if len(sessions) < stage["minimum_provider_sessions"] or (
                maximum is not None and len(sessions) > maximum
            ):
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS session count violates sealed stage")
            calls = {
                item.get("tool"): item.get("call_count")
                for item in canonical_tool_receipts
                if isinstance(item, Mapping)
            }
            if any(calls.get(tool, 0) < 1 for tool in stage["required_tools"]):
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS lacks a required observed tool call")
            if not all(item["passed"] and item["evidence_paths"] for item in criteria):
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS requires every criterion and evidence")
            if result["failure_code"] is not None:
                raise LiveCampaignError("STAGE_FALSE_PASS", "PASS cannot have a failure code")
        elif not isinstance(result["failure_code"], str) or not result["failure_code"]:
            raise LiveCampaignError("STAGE_FAILURE_CODE_REQUIRED", "non-PASS stage requires failure_code")
        receipt: dict[str, Any] = {
            "schema_version": STAGE_RECEIPT_SCHEMA_VERSION,
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
            "authorization_sha256": authorization["authorization_sha256"],
            "stage_id": stage["stage_id"],
            "stage_sha256": stage_sha256(stage),
            "attempt_id": token["attempt_id"],
            "attempt_token_sha256": token["token_sha256"],
            "idempotency_key": token["idempotency_key"],
            "status": status,
            "provider_invocation_state": result["provider_invocation_state"],
            "requested_model": "grok-4.6",
            "resolved_model": result["resolved_model"],
            "observed_backend_model": result["observed_backend_model"],
            "trace_integrity": result["trace_integrity"],
            "tool_receipts": canonical_tool_receipts,
            "session_ids": sessions,
            "run_ids": canonical_run_ids,
            "evidence": evidence,
            "criteria": criteria,
            "summary": result["summary"],
            "failure_code": result["failure_code"],
            "started_at": started_at,
            "finished_at": utc_now(),
        }
        receipt["receipt_sha256"] = stage_receipt_sha256(receipt)
        _validate_schema(receipt, "live-campaign-stage-receipt.v1.schema.json")
        return receipt


class LiveCampaignAttemptAuthorizer:
    """Callable passed to the live adapter before every provider subprocess."""

    def __init__(self, token_path: str | os.PathLike[str]) -> None:
        self.token_path, _ = _safe_existing_file(token_path, label="live attempt token")
        try:
            # root/live-campaigns/campaign/stages/stage/attempts/attempt/token
            self.root = self.token_path.parents[6]
        except IndexError as exc:
            raise LiveCampaignError("ATTEMPT_TOKEN_PATH_INVALID", "attempt token path is too shallow") from exc
        self.store = LiveCampaignStore(self.root)

    @staticmethod
    def _invocation_field(invocation: Any, name: str) -> Any:
        if isinstance(invocation, Mapping):
            return invocation.get(name)
        return getattr(invocation, name, None)

    def __call__(self, invocation: Any) -> dict[str, Any]:
        token = self.store._read_canonical(self.token_path, label="live attempt token")
        _validate_schema(token, "live-campaign-attempt-token.v1.schema.json")
        if token["token_sha256"] != attempt_token_sha256(token):
            raise LiveCampaignError("ATTEMPT_TOKEN_HASH_MISMATCH", "attempt token was modified")
        verification = self.store.verify(token["campaign_id"])
        campaign_root, campaign, authorization, state = self.store._load_core(token["campaign_id"])
        stage = self.store._stage(campaign, token["stage_id"])
        self.store._require_current_active_alignment(campaign, authorization)
        expected_token_path = (
            campaign_root
            / "stages"
            / token["stage_id"]
            / "attempts"
            / ("attempt-" + token["attempt_id"].removeprefix("attempt_")[:20])
            / "token.v1.json"
        )
        if self.token_path != expected_token_path:
            raise LiveCampaignError(
                "ATTEMPT_TOKEN_PATH_INVALID", "attempt token is outside its exact stage path"
            )
        current = state["stages"][token["stage_id"]]
        if current["status"] != "RUNNING" or current["attempt_id"] != token["attempt_id"]:
            raise LiveCampaignError("ATTEMPT_TOKEN_INACTIVE", "stage attempt is no longer active")
        if (
            token["campaign_sha256"] != verification["campaign_sha256"]
            or token["authorization_sha256"] != verification["authorization_sha256"]
            or token["stage_sha256"] != stage_sha256(stage)
            or token["execution_policy"] != authorization["execution_policy"]
        ):
            raise LiveCampaignError("ATTEMPT_TOKEN_BINDING_STALE", "attempt token binding drifted")
        preflight = self.store._read_canonical(
            campaign_root / "preflight" / "receipt.v1.json", label="campaign preflight receipt"
        )
        if preflight["status"] != "PASS" or preflight["receipt_sha256"] != token["preflight_receipt_sha256"]:
            raise LiveCampaignError("ATTEMPT_PREFLIGHT_STALE", "attempt preflight is not the bound PASS")
        identity = {
            name: self._invocation_field(invocation, name)
            for name in ("run_id", "attempt_id", "session_id")
        }
        if not all(isinstance(value, str) and value.strip() for value in identity.values()):
            raise LiveCampaignError("PROVIDER_INVOCATION_IDENTITY_INVALID", "run/attempt/session IDs are required")
        try:
            uuid.UUID(identity["session_id"])
        except (ValueError, TypeError) as exc:
            raise LiveCampaignError("PROVIDER_INVOCATION_IDENTITY_INVALID", "session_id must be UUID") from exc
        tool_contract = self._invocation_field(invocation, "tool_contract")
        frozen_corpus_sha256 = self._invocation_field(
            invocation, "frozen_corpus_sha256"
        )
        frozen_corpus_payload_sha256 = self._invocation_field(
            invocation, "frozen_corpus_payload_sha256"
        )
        # Dataclass properties are resolved by getattr above. Mapping callers
        # must carry their already-validated hashes explicitly.
        if tool_contract == "WEB":
            allowed_tools = list(token["execution_policy"]["allowed_tools"])
            if frozen_corpus_sha256 is not None or frozen_corpus_payload_sha256 is not None:
                raise LiveCampaignError(
                    "PROVIDER_TOOL_CONTRACT_INVALID",
                    "WEB invocations cannot carry a frozen corpus binding",
                )
        elif tool_contract == "NONE":
            if token["stage_id"] != "PROFILE":
                raise LiveCampaignError(
                    "PROVIDER_TOOL_CONTRACT_UNAUTHORIZED",
                    "the no-tool frozen-corpus contract is authorized only in PROFILE",
                )
            if not all(
                isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (
                    frozen_corpus_sha256,
                    frozen_corpus_payload_sha256,
                )
            ):
                raise LiveCampaignError(
                    "PROVIDER_FROZEN_CORPUS_BINDING_INVALID",
                    "NONE requires sealed corpus and inline-payload SHA-256 bindings",
                )
            allowed_tools = []
        else:
            raise LiveCampaignError(
                "PROVIDER_TOOL_CONTRACT_INVALID",
                "provider invocation tool_contract must be WEB or NONE",
            )
        grant_id = sha256_bytes(canonical_json(identity))[:32]
        grant_path = self.token_path.parent / "grants" / f"grant-{grant_id[:20]}.json"
        grants_dir = grant_path.parent
        grants_dir.mkdir(parents=True, exist_ok=True)
        with _ExclusiveFileLock(campaign_root / ".campaign.lock"):
            existing_grants = list(grants_dir.glob("grant-*.json"))
            maximum = token["maximum_provider_sessions"]
            if not grant_path.exists() and maximum is not None and len(existing_grants) >= maximum:
                raise LiveCampaignError("PROVIDER_SESSION_ENVELOPE_EXHAUSTED", "stage session envelope exhausted")
            grant: dict[str, Any] = {
                "schema_version": "live-provider-invocation-grant.v1",
                "campaign_id": token["campaign_id"],
                "authorization_sha256": token["authorization_sha256"],
                "stage_id": token["stage_id"],
                "stage_attempt_id": token["attempt_id"],
                **identity,
                "requested_model": token["execution_policy"]["requested_model"],
                "tool_contract": tool_contract,
                "allowed_tools": allowed_tools,
                "frozen_corpus_sha256": frozen_corpus_sha256,
                "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
                "issued_at": utc_now(),
            }
            grant["grant_sha256"] = _unsigned_sha256(grant, "grant_sha256")
            if grant_path.exists():
                existing = self.store._read_canonical(grant_path, label="provider invocation grant")
                replay = deepcopy(grant)
                replay["issued_at"] = existing.get("issued_at")
                replay["grant_sha256"] = _unsigned_sha256(replay, "grant_sha256")
                if existing != replay:
                    raise LiveCampaignError("PROVIDER_GRANT_CONFLICT", "provider grant replay differs")
                grant = existing
            else:
                self.store._write_once(grant_path, grant)
                self.store._append_event(
                    campaign_root,
                    "PROVIDER_INVOCATION_AUTHORIZED",
                    {
                        "stage_id": token["stage_id"],
                        "stage_attempt_id": token["attempt_id"],
                        "run_id": identity["run_id"],
                        "attempt_id": identity["attempt_id"],
                        "session_id": identity["session_id"],
                        "tool_contract": tool_contract,
                        "frozen_corpus_sha256": frozen_corpus_sha256,
                        "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
                        "grant_sha256": grant["grant_sha256"],
                    },
                )
        return {
            "campaign_id": token["campaign_id"],
            "authorization_sha256": token["authorization_sha256"],
            "stage_id": token["stage_id"],
            "run_id": identity["run_id"],
            "attempt_id": identity["attempt_id"],
            "session_id": identity["session_id"],
            "requested_model": token["execution_policy"]["requested_model"],
            "tool_contract": tool_contract,
            "allowed_tools": allowed_tools,
            "frozen_corpus_sha256": frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
            "authorization_grant_path": grant_path.relative_to(self.root).as_posix(),
            "authorization_grant_sha256": grant["grant_sha256"],
        }


def require_live_token_enabled() -> bool:
    """True when shared/server deploys opt in to attempt-token gating."""

    value = os.environ.get("RESEARCH_SWARM_REQUIRE_LIVE_TOKEN", "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def live_campaign_token_required_message(detail: str | None = None) -> str:
    """Error text that teaches the hardened-mode authorization path."""

    path = (
        "Authorize via: research-swarm live-campaign prepare → preflight → "
        "authorize-stage (or authorize), then set RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN "
        "to the issued token path. Opt out of this gate by unsetting "
        "RESEARCH_SWARM_REQUIRE_LIVE_TOKEN (local login is the default authorization)."
    )
    if detail:
        return f"{detail.rstrip('.')}. {path}"
    return path


def invocation_authorizer_from_environment() -> LiveCampaignAttemptAuthorizer | None:
    """Return a campaign authorizer, or None when local login is enough.

    Default: no token required — the authenticated Grok CLI is the authority.
    When ``RESEARCH_SWARM_REQUIRE_LIVE_TOKEN`` is enabled, a missing token raises
    ``LIVE_CAMPAIGN_TOKEN_REQUIRED`` with the authorization path in the message.
    """

    token = os.environ.get("RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN")
    if token:
        return LiveCampaignAttemptAuthorizer(token)
    if require_live_token_enabled():
        raise LiveCampaignError(
            "LIVE_CAMPAIGN_TOKEN_REQUIRED",
            live_campaign_token_required_message(
                "RESEARCH_SWARM_REQUIRE_LIVE_TOKEN=1 requires RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN"
            ),
        )
    return None


__all__ = [
    "ALIGNMENT_SCHEMA_VERSION",
    "ATTEMPT_TOKEN_SCHEMA_VERSION",
    "AUTHORIZATION_SCHEMA_VERSION",
    "CAMPAIGN_SCHEMA_VERSION",
    "LiveCampaignAttemptAuthorizer",
    "LiveCampaignError",
    "LiveCampaignStore",
    "LiveStageContext",
    "PREFLIGHT_SCHEMA_VERSION",
    "SCHEMA_NAMES",
    "STAGE_ORDER",
    "STAGE_RECEIPT_SCHEMA_VERSION",
    "alignment_sha256",
    "attempt_token_sha256",
    "authorization_sha256",
    "invocation_authorizer_from_environment",
    "live_campaign_token_required_message",
    "require_live_token_enabled",
    "live_campaign_sha256",
    "preflight_receipt_sha256",
    "stage_receipt_sha256",
    "stage_sha256",
    "validate_live_alignment",
    "validate_live_campaign",
]
