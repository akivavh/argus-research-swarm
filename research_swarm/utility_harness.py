"""Sealed U4 paired-utility harness.

The harness deliberately owns no provider boundary.  Corpus acquisition, arm
execution, U3 read-back, and blind judging are injected.  This keeps the U4
mechanism testable without a network while making a live decision fail closed
unless a separately sealed U3 campaign has passed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from schemas import schema_path

from .archive import RunArchive, canonical_json, sha256_bytes
from .intake import validate_research_request
from .utility_evaluation import evaluate_adaptive_utility


ARMS = ("SINGLE_DIRECT", "AUTO_ADAPTIVE")
WORKLOAD_CLASSES = ("SIMPLE", "SOCIAL_BATCH", "PANEL_SCIENCE")
EXECUTION_MODES = ("MECHANISM_DRY_RUN", "LIVE_UTILITY")
U3_STAGE_IDS = ("C0", "C1", "CAPACITY", "C2", "PROFILE", "C3")

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PLAN_SCHEMA = "u4-held-out-utility-plan.v1.schema.json"
_ARM_SCHEMA = "u4-arm-execution.v1.schema.json"
_BLIND_SCHEMA = "u4-blind-package.v1.schema.json"
_RESULT_SCHEMA = "u4-utility-result.v1.schema.json"
_ROUTES = frozenset({"SINGLE", "HOMOGENEOUS_BATCHES", "ADAPTIVE_PROFESSIONAL_PANEL"})
_ARM_LABELS = frozenset(value.casefold() for value in ARMS)


class UtilityHarnessError(RuntimeError):
    """The U4 comparison is invalid, incomplete, or outside its authority."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class UtilityCorpusContext:
    execution_id: str
    execution_mode: str
    plan: Mapping[str, Any]
    workload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class UtilityArmContext:
    execution_id: str
    execution_mode: str
    plan: Mapping[str, Any]
    workload: Mapping[str, Any]
    arm: str
    order_index: int
    request: Mapping[str, Any]
    frozen_corpus: Mapping[str, Any]
    question_sha256: str
    corpus_sha256: str
    tool_contract_sha256: str
    envelope_sha256: str
    archive_path: Path


class UtilityCorpusAcquirer(Protocol):
    def acquire(self, context: UtilityCorpusContext) -> Mapping[str, Any]: ...


class UtilityArmDriver(Protocol):
    def run(self, context: UtilityArmContext) -> Mapping[str, Any]: ...


class UtilityBlindJudge(Protocol):
    def __call__(self, package: Mapping[str, Any]) -> Mapping[str, Any]: ...


class U3PassReader(Protocol):
    def __call__(self) -> Mapping[str, Any]: ...


def _json_copy(value: Any, *, label: str) -> Any:
    """Round-trip a value through canonical JSON and reject non-JSON payloads."""

    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise UtilityHarnessError("U4_NON_JSON_VALUE", f"{label} is not canonical JSON") from exc


def _validate_schema(value: Mapping[str, Any], name: str) -> None:
    try:
        schema = json.loads(schema_path(name).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        errors = sorted(
            Draft202012Validator(schema).iter_errors(dict(value)),
            key=lambda item: tuple(str(part) for part in item.absolute_path),
        )
    except OSError as exc:
        raise UtilityHarnessError("U4_SCHEMA_UNAVAILABLE", name) from exc
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "$"
        raise UtilityHarnessError(
            "U4_SCHEMA_INVALID", f"{name} rejected {location}: {first.message}"
        )


def _unsigned_sha256(value: Mapping[str, Any], field: str) -> str:
    body = deepcopy(dict(value))
    body.pop(field, None)
    return sha256_bytes(canonical_json(body))


def utility_plan_sha256(plan: Mapping[str, Any]) -> str:
    """Return the semantic seal for a U4 plan."""

    return _unsigned_sha256(plan, "plan_sha256")


def u3_gate_sha256(gate: Mapping[str, Any]) -> str:
    """Bind a post-U3 live pack to the exact verified U3 status read-back."""

    return sha256_bytes(canonical_json(_json_copy(gate, label="U3 gate")))


def _validate_selected_request(raw: Mapping[str, Any], *, workload_id: str) -> dict[str, Any]:
    if "mode" in raw:
        raise UtilityHarnessError(
            "U4_ARM_POLICY_PREFILLED", f"{workload_id} must not preselect request.mode"
        )
    if "seed_urls" in raw:
        raise UtilityHarnessError(
            "U4_SOURCE_PREFILLED", f"{workload_id} must not contain seed_urls"
        )
    try:
        request = validate_research_request({**dict(raw), "mode": "SINGLE"})
    except Exception as exc:
        raise UtilityHarnessError(
            "U4_WORKLOAD_REQUEST_INVALID", f"{workload_id}: {exc}"
        ) from exc
    # Validation may add runtime defaults; the presealed workload bytes must
    # remain exactly as selected rather than being silently rewritten here.
    _ = request
    return dict(raw)


def validate_utility_plan(
    plan: Mapping[str, Any], *, require_frozen: bool = False
) -> dict[str, Any]:
    """Validate the six-slot precommitment or a subsequently frozen pack."""

    if not isinstance(plan, Mapping):
        raise UtilityHarnessError("U4_PLAN_INVALID", "plan must be an object")
    normalized = _json_copy(plan, label="utility plan")
    _validate_schema(normalized, _PLAN_SCHEMA)
    if normalized["plan_sha256"] != utility_plan_sha256(normalized):
        raise UtilityHarnessError("U4_PLAN_HASH_MISMATCH", "plan_sha256 does not match")

    workloads = normalized["workloads"]
    if len(workloads) != 6:
        raise UtilityHarnessError("U4_PACK_SIZE_INVALID", "exactly six workload slots are required")
    ids = [row["workload_id"] for row in workloads]
    if len(ids) != len(set(ids)):
        raise UtilityHarnessError("U4_WORKLOAD_ID_DUPLICATED", "workload IDs must be unique")
    class_counts = {name: 0 for name in WORKLOAD_CLASSES}
    first_counts = {arm: 0 for arm in ARMS}
    class_first: dict[str, set[str]] = {name: set() for name in WORKLOAD_CLASSES}
    for row in workloads:
        workload_class = row["workload_class"]
        if workload_class not in class_counts:
            raise UtilityHarnessError("U4_WORKLOAD_CLASS_INVALID", workload_class)
        class_counts[workload_class] += 1
        order = row["execution_order"]
        if len(order) != 2 or set(order) != set(ARMS):
            raise UtilityHarnessError(
                "U4_ORDER_INVALID", f"{row['workload_id']} must run each arm exactly once"
            )
        first_counts[order[0]] += 1
        class_first[workload_class].add(order[0])
        if row["selection_state"] == "FROZEN":
            row["request"] = _validate_selected_request(
                row["request"], workload_id=row["workload_id"]
            )
        elif row.get("request") is not None:
            raise UtilityHarnessError(
                "U4_PLACEHOLDER_LEAK", f"{row['workload_id']} includes a question before selection"
            )

    if class_counts != {name: 2 for name in WORKLOAD_CLASSES}:
        raise UtilityHarnessError(
            "U4_CLASS_BALANCE_INVALID", "the pack requires two workloads in each class"
        )
    if first_counts != {arm: 3 for arm in ARMS} or any(
        values != set(ARMS) for values in class_first.values()
    ):
        raise UtilityHarnessError(
            "U4_ORDER_NOT_COUNTERBALANCED",
            "first-arm order must be 3/3 overall and 1/1 inside every class",
        )

    status = normalized["selection_status"]
    frozen = all(row["selection_state"] == "FROZEN" for row in workloads)
    if status == "SELECTION_AFTER_U3" and frozen:
        raise UtilityHarnessError("U4_SELECTION_STATE_INVALID", "placeholder plan cannot be frozen")
    if status != "SELECTION_AFTER_U3" and not frozen:
        raise UtilityHarnessError("U4_SELECTION_STATE_INVALID", "frozen plan has unresolved slots")
    if require_frozen and not frozen:
        raise UtilityHarnessError(
            "U4_WORKLOADS_NOT_SELECTED",
            "six evaluator-only questions must be frozen after U3 and before arm execution",
        )
    return normalized


def load_utility_plan(path: str | Path, *, require_frozen: bool = False) -> dict[str, Any]:
    selected = Path(path).expanduser().resolve(strict=True)
    try:
        value = json.loads(selected.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise UtilityHarnessError("U4_PLAN_UNREADABLE", str(selected)) from exc
    return validate_utility_plan(value, require_frozen=require_frozen)


def _validate_u3_pass(
    plan: Mapping[str, Any], reader: U3PassReader | None
) -> tuple[dict[str, Any], str]:
    if reader is None:
        raise UtilityHarnessError(
            "U4_U3_PASS_REQUIRED", "LIVE_UTILITY requires a sealed U3 PASS read-back"
        )
    try:
        gate = _json_copy(reader(), label="U3 gate read-back")
    except UtilityHarnessError:
        raise
    except Exception as exc:
        raise UtilityHarnessError("U4_U3_READBACK_FAILED", type(exc).__name__) from exc
    if not isinstance(gate, Mapping):
        raise UtilityHarnessError("U4_U3_GATE_INVALID", "U3 read-back must be an object")
    expected_stages = {stage_id: "PASS" for stage_id in U3_STAGE_IDS}
    if (
        gate.get("verified") is not True
        or gate.get("status") != "PASS"
        or gate.get("preflight_status") != "PASS"
        or gate.get("stage_statuses") != expected_stages
    ):
        raise UtilityHarnessError(
            "U4_U3_PASS_REQUIRED", "U3 read-back does not prove every sealed stage PASS"
        )
    digest = u3_gate_sha256(gate)
    receipt = plan.get("selection_receipt")
    if not isinstance(receipt, Mapping) or receipt.get("u3_gate_sha256") != digest:
        raise UtilityHarnessError(
            "U4_SELECTION_U3_BINDING_MISMATCH",
            "live workload selection is not bound to this exact U3 PASS",
        )
    return dict(gate), digest


def _validate_corpus(
    raw: Mapping[str, Any], *, workload_id: str, execution_mode: str
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise UtilityHarnessError("U4_CORPUS_INVALID", "corpus acquirer must return an object")
    corpus = _json_copy(raw, label=f"{workload_id} frozen corpus")
    required = {
        "schema_version",
        "workload_id",
        "capture_mode",
        "observability_fingerprint",
        "provider_call_count",
        "network_used",
        "receipts",
        "content",
    }
    if set(corpus) != required or corpus.get("schema_version") != "utility-frozen-corpus.v1":
        raise UtilityHarnessError("U4_CORPUS_INVALID", "frozen corpus shape is invalid")
    if corpus["workload_id"] != workload_id:
        raise UtilityHarnessError("U4_CORPUS_BINDING_MISMATCH", workload_id)
    if not isinstance(corpus["observability_fingerprint"], str) or not _SHA256.fullmatch(
        corpus["observability_fingerprint"]
    ):
        raise UtilityHarnessError("U4_CORPUS_INVALID", "observability fingerprint is invalid")
    calls = corpus["provider_call_count"]
    if isinstance(calls, bool) or not isinstance(calls, int) or calls < 0:
        raise UtilityHarnessError("U4_CORPUS_INVALID", "provider_call_count is invalid")
    if not isinstance(corpus["network_used"], bool) or not isinstance(corpus["receipts"], list):
        raise UtilityHarnessError("U4_CORPUS_INVALID", "corpus receipts/network fields are invalid")
    if execution_mode == "MECHANISM_DRY_RUN" and (
        calls != 0 or corpus["network_used"] is not False or corpus["receipts"] != []
    ):
        raise UtilityHarnessError(
            "U4_DRY_RUN_EXTERNAL_ACTIVITY",
            "mechanism corpus acquisition must have zero provider/network activity",
        )
    return corpus


def _contains_arm_label(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).casefold() in _ARM_LABELS or _contains_arm_label(child)
            for key, child in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_arm_label(child) for child in value)
    if isinstance(value, str):
        folded = value.casefold()
        return any(label in folded for label in _ARM_LABELS)
    return False


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 12)


def _validate_arm_result(
    raw: Mapping[str, Any], *, context: UtilityArmContext
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(raw, Mapping):
        raise UtilityHarnessError("U4_ARM_RESULT_INVALID", "arm driver must return an object")
    result = _json_copy(raw, label=f"{context.workload['workload_id']} {context.arm} result")
    _validate_schema(result, _ARM_SCHEMA)
    if result["workload_id"] != context.workload["workload_id"] or result["arm"] != context.arm:
        raise UtilityHarnessError("U4_ARM_RESULT_BINDING_MISMATCH", context.arm)
    binding = context.plan["shared_bindings"]["model"]
    if (
        result["requested_model"] != binding["requested_model"]
        or result["resolved_model"] != binding["resolved_model"]
        or result["observed_backend_model"] != binding["observed_backend_model"]
    ):
        raise UtilityHarnessError("U4_MODEL_BINDING_MISMATCH", context.arm)
    if result["route"] not in _ROUTES:
        raise UtilityHarnessError("U4_ROUTE_INVALID", result["route"])
    if context.arm == "SINGLE_DIRECT" and result["route"] != "SINGLE":
        raise UtilityHarnessError("U4_BASELINE_ROUTE_INVALID", "SINGLE_DIRECT must remain SINGLE")
    if result["trace_valid"] is not True:
        raise UtilityHarnessError("U4_TRACE_INVALID", context.arm)
    if context.execution_mode == "MECHANISM_DRY_RUN":
        if (
            result["provider_invocation_state"] != "SIMULATED"
            or result["provider_call_count"] != 0
            or result["network_used"] is not False
            or result["provider_receipts"] != []
        ):
            raise UtilityHarnessError(
                "U4_DRY_RUN_EXTERNAL_ACTIVITY",
                "mechanism arm must be simulated with zero provider/network activity",
            )
    elif (
        result["provider_invocation_state"] != "INVOKED"
        or result["provider_call_count"] < 1
        or not result["provider_receipts"]
    ):
        raise UtilityHarnessError(
            "U4_LIVE_TRACE_REQUIRED", "live arm lacks an observed provider receipt"
        )
    if _contains_arm_label(result["judge_report"]):
        raise UtilityHarnessError(
            "U4_BLINDING_LEAK", "judge_report contains an arm identity token"
        )

    inputs = result["metric_inputs"]
    claim_count = inputs["claim_count"]
    supported = inputs["supported_claim_count"]
    critical = inputs["critical_claim_count"]
    critical_supported = inputs["critical_supported_count"]
    citations = inputs["citation_count"]
    verified = inputs["verified_citation_count"]
    if not (0 <= supported <= claim_count and 0 <= critical_supported <= critical <= claim_count):
        raise UtilityHarnessError("U4_METRIC_INPUT_INVALID", "claim counts are inconsistent")
    if not 0 <= verified <= citations:
        raise UtilityHarnessError("U4_METRIC_INPUT_INVALID", "citation counts are inconsistent")
    metrics = {
        "attempt_count": result["attempt_count"],
        "critical_unsupported_count": critical - critical_supported,
        "coverage_score": _ratio(supported, claim_count),
        "evidence_fidelity_score": _ratio(verified, citations),
    }
    metrics["metric_inputs_sha256"] = sha256_bytes(canonical_json(inputs))
    metrics["metrics_sha256"] = sha256_bytes(canonical_json(metrics))
    return result, metrics


def _archive_reference(archive: RunArchive) -> dict[str, Any]:
    verification = archive.verify()
    if not verification.valid or not verification.sealed or not verification.seal_sha256:
        raise UtilityHarnessError(
            "U4_ARCHIVE_VERIFICATION_FAILED", "; ".join(verification.errors)
        )
    return {
        "run_id": archive.run_id,
        "uri": archive.uri,
        "seal_sha256": verification.seal_sha256,
        "checked_files": verification.checked_files,
    }


def _run_id(execution_id: str, *parts: str) -> str:
    digest = sha256_bytes(canonical_json([execution_id, *parts]))[:28]
    return "u4-" + digest


def _make_comparison_arm(
    *,
    result: Mapping[str, Any],
    metrics: Mapping[str, Any],
    context: UtilityArmContext,
    web_comparable: bool,
) -> dict[str, Any]:
    return {
        "question_sha256": context.question_sha256,
        "corpus_sha256": context.corpus_sha256,
        "tool_contract_sha256": context.tool_contract_sha256,
        "envelope_sha256": context.envelope_sha256,
        "requested_model": result["requested_model"],
        "resolved_model": result["resolved_model"],
        "observed_backend_model": result["observed_backend_model"],
        "route": result["route"],
        "attempt_count": metrics["attempt_count"],
        "critical_unsupported_count": metrics["critical_unsupported_count"],
        "coverage_score": metrics["coverage_score"],
        "evidence_fidelity_score": metrics["evidence_fidelity_score"],
        "sealed": True,
        "trace_valid": result["trace_valid"],
        "web_observability_comparable": web_comparable,
    }


def _blind_package_sha256(package: Mapping[str, Any]) -> str:
    return _unsigned_sha256(package, "package_sha256")


def _validate_judge_result(
    raw: Mapping[str, Any], *, package_sha256: str, workload_ids: set[str]
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise UtilityHarnessError("U4_JUDGE_RESULT_INVALID", "judge result must be an object")
    result = _json_copy(raw, label="blind judge result")
    required = {
        "schema_version",
        "judge_id",
        "package_sha256",
        "web_used",
        "tools_used",
        "winners",
    }
    if set(result) != required or result["schema_version"] != "u4-blind-judge-result.v1":
        raise UtilityHarnessError("U4_JUDGE_RESULT_INVALID", "judge result shape is invalid")
    if (
        not isinstance(result["judge_id"], str)
        or not result["judge_id"].strip()
        or result["package_sha256"] != package_sha256
        or result["web_used"] is not False
        or result["tools_used"] != []
    ):
        raise UtilityHarnessError(
            "U4_JUDGE_NOT_OFFLINE_BLIND", "judge identity/package/isolation binding is invalid"
        )
    winners = result["winners"]
    if not isinstance(winners, Mapping) or set(winners) != workload_ids:
        raise UtilityHarnessError("U4_JUDGE_RESULT_INVALID", "judge workload coverage is invalid")
    if any(value not in {"X", "Y", "TIE"} for value in winners.values()):
        raise UtilityHarnessError("U4_JUDGE_RESULT_INVALID", "judge winner must be X, Y, or TIE")
    return result


def _no_decision_projection(reason: str) -> dict[str, Any]:
    return {
        "schema_version": "adaptive-utility-decision.v1",
        "decision": "NO_DECISION",
        "reason": reason,
        "simple_single_retained": False,
        "complex_treatment_wins": 0,
        "regressions": [],
    }


@dataclass(slots=True)
class UtilityHarness:
    """Execute and seal one paired U4 comparison through injected boundaries."""

    root: Path
    corpus_acquirer: UtilityCorpusAcquirer
    arm_driver: UtilityArmDriver
    judges: Sequence[UtilityBlindJudge]
    u3_pass_reader: U3PassReader | None = None

    def run(
        self,
        plan: Mapping[str, Any],
        *,
        execution_id: str,
        execution_mode: str = "MECHANISM_DRY_RUN",
    ) -> dict[str, Any]:
        if execution_mode not in EXECUTION_MODES:
            raise UtilityHarnessError("U4_EXECUTION_MODE_INVALID", execution_mode)
        if not isinstance(execution_id, str) or not _IDENTIFIER.fullmatch(execution_id):
            raise UtilityHarnessError("U4_EXECUTION_ID_INVALID", str(execution_id))
        if len(self.judges) != 2:
            raise UtilityHarnessError(
                "U4_EXACTLY_TWO_JUDGES_REQUIRED",
                "current policy permits exactly two judges and no disagreement tiebreaker",
            )
        normalized = validate_utility_plan(plan, require_frozen=True)
        if execution_mode == "LIVE_UTILITY":
            if (
                normalized["selection_status"] != "FROZEN_FOR_LIVE"
                or normalized["authority"]["live_utility_allowed"] is not True
            ):
                raise UtilityHarnessError(
                    "U4_LIVE_PACK_NOT_AUTHORIZED", "a post-U3 frozen live pack is required"
                )
            u3_gate, u3_digest = _validate_u3_pass(normalized, self.u3_pass_reader)
        else:
            if normalized["selection_status"] != "FROZEN_FOR_MECHANISM":
                raise UtilityHarnessError(
                    "U4_MECHANISM_PACK_REQUIRED", "dry run requires controlled fixture questions"
                )
            u3_gate, u3_digest = None, None

        root = Path(self.root).expanduser().resolve()
        evaluation = RunArchive(root, _run_id(execution_id, "evaluation"))
        planned_ids = [evaluation.run_id]
        for workload in normalized["workloads"]:
            planned_ids.extend(
                _run_id(execution_id, workload["workload_id"], arm) for arm in ARMS
            )
        collisions = [run_id for run_id in planned_ids if (root / "runs" / run_id).exists()]
        if collisions:
            raise UtilityHarnessError(
                "U4_EXECUTION_ID_CONFLICT", "archive already exists for this execution_id"
            )

        evaluation.create(
            {
                "schema_version": "u4-utility-evaluation-request.v1",
                "execution_id": execution_id,
                "execution_mode": execution_mode,
                "plan_id": normalized["plan_id"],
            },
            manifest={
                "artifact_kind": "U4_UTILITY_EVALUATION",
                "plan_sha256": normalized["plan_sha256"],
                "execution_mode": execution_mode,
            },
        )
        evaluation.write_atomic("artifacts/plan.v1.json", normalized)
        if u3_gate is not None:
            evaluation.write_atomic("artifacts/u3-pass-readback.v1.json", u3_gate)
        evaluation.append_event(
            "U4_EXECUTION_STARTED",
            {
                "execution_mode": execution_mode,
                "plan_sha256": normalized["plan_sha256"],
                "u3_gate_sha256": u3_digest,
            },
        )

        corpus_rows: list[dict[str, Any]] = []
        execution_order: list[dict[str, Any]] = []
        archive_rows: list[dict[str, Any]] = []
        metric_rows: list[dict[str, Any]] = []
        arm_values: dict[tuple[str, str], dict[str, Any]] = {}
        total_provider_calls = 0

        for workload in normalized["workloads"]:
            workload_id = workload["workload_id"]
            corpus_context = UtilityCorpusContext(
                execution_id=execution_id,
                execution_mode=execution_mode,
                plan=deepcopy(normalized),
                workload=deepcopy(workload),
            )
            corpus = _validate_corpus(
                self.corpus_acquirer.acquire(corpus_context),
                workload_id=workload_id,
                execution_mode=execution_mode,
            )
            corpus_sha = sha256_bytes(canonical_json(corpus))
            total_provider_calls += corpus["provider_call_count"]
            corpus_path = f"artifacts/corpora/{workload_id}.v1.json"
            corpus_artifact = evaluation.write_atomic(corpus_path, corpus)
            corpus_rows.append(
                {
                    "workload_id": workload_id,
                    "corpus_sha256": corpus_sha,
                    "observability_fingerprint": corpus["observability_fingerprint"],
                    "provider_call_count": corpus["provider_call_count"],
                    "artifact": corpus_artifact,
                }
            )

            base_request = dict(workload["request"])
            question_sha = sha256_bytes(base_request["question"].encode("utf-8"))
            tool_sha = sha256_bytes(canonical_json(normalized["shared_bindings"]["tool_contract"]))
            envelope = {
                "request": {
                    key: value for key, value in base_request.items() if key != "question"
                },
                "execution_envelope": normalized["shared_bindings"]["execution_envelope"],
                "corpus_policy": normalized["shared_bindings"]["corpus_policy"],
            }
            envelope_sha = sha256_bytes(canonical_json(envelope))
            execution_order.append(
                {"workload_id": workload_id, "arms": list(workload["execution_order"])}
            )

            for order_index, arm in enumerate(workload["execution_order"]):
                request = validate_research_request(
                    {
                        **base_request,
                        "mode": "SINGLE" if arm == "SINGLE_DIRECT" else "AUTO",
                    }
                ).to_dict()
                archive = RunArchive(root, _run_id(execution_id, workload_id, arm))
                archive.create(
                    request,
                    manifest={
                        "artifact_kind": "U4_UTILITY_ARM",
                        "execution_id": execution_id,
                        "execution_mode": execution_mode,
                        "plan_sha256": normalized["plan_sha256"],
                        "workload_id": workload_id,
                        "workload_class": workload["workload_class"],
                        "arm": arm,
                        "order_index": order_index,
                        "question_sha256": question_sha,
                        "corpus_sha256": corpus_sha,
                        "tool_contract_sha256": tool_sha,
                        "envelope_sha256": envelope_sha,
                    },
                )
                archive.write_atomic("artifacts/frozen-corpus.v1.json", corpus)
                archive.write_atomic(
                    "artifacts/shared-bindings.v1.json",
                    {
                        "question_sha256": question_sha,
                        "corpus_sha256": corpus_sha,
                        "tool_contract_sha256": tool_sha,
                        "envelope_sha256": envelope_sha,
                        "model": normalized["shared_bindings"]["model"],
                    },
                )
                context = UtilityArmContext(
                    execution_id=execution_id,
                    execution_mode=execution_mode,
                    plan=deepcopy(normalized),
                    workload=deepcopy(workload),
                    arm=arm,
                    order_index=order_index,
                    request=request,
                    frozen_corpus=deepcopy(corpus),
                    question_sha256=question_sha,
                    corpus_sha256=corpus_sha,
                    tool_contract_sha256=tool_sha,
                    envelope_sha256=envelope_sha,
                    archive_path=archive.path,
                )
                archive.append_event(
                    "U4_ARM_STARTED", {"arm": arm, "order_index": order_index}
                )
                try:
                    result, metrics = _validate_arm_result(
                        self.arm_driver.run(context), context=context
                    )
                except Exception as exc:
                    failure = {
                        "schema_version": "u4-arm-failure.v1",
                        "code": str(getattr(exc, "code", "U4_ARM_DRIVER_FAILED")),
                        "exception_type": type(exc).__name__,
                    }
                    archive.write_atomic("final/failure.v1.json", failure)
                    archive.append_event("U4_ARM_FAILED", failure)
                    archive.seal()
                    raise
                archive.write_atomic("provider/raw-output.v1.json", result["raw_output"])
                archive.write_atomic(
                    "provider/provider-receipts.v1.json", result["provider_receipts"]
                )
                archive.write_atomic("final/judge-report.v1.json", result["judge_report"])
                archive.write_atomic("final/metric-inputs.v1.json", result["metric_inputs"])
                archive.write_atomic("final/deterministic-metrics.v1.json", metrics)
                archive.write_atomic("final/driver-result.v1.json", result)
                archive.append_event(
                    "U4_ARM_COMPLETED",
                    {
                        "arm": arm,
                        "metrics_sha256": metrics["metrics_sha256"],
                        "web_observability_fingerprint": result[
                            "web_observability_fingerprint"
                        ],
                    },
                )
                archive.seal()
                reference = _archive_reference(archive)
                archive_rows.append(
                    {
                        "workload_id": workload_id,
                        "arm": arm,
                        "order_index": order_index,
                        **reference,
                    }
                )
                metric_rows.append(
                    {"workload_id": workload_id, "arm": arm, **metrics}
                )
                total_provider_calls += result["provider_call_count"]
                arm_values[(workload_id, arm)] = {
                    "result": result,
                    "metrics": metrics,
                    "context": context,
                }

        if execution_mode == "MECHANISM_DRY_RUN" and total_provider_calls != 0:
            raise UtilityHarnessError(
                "U4_DRY_RUN_EXTERNAL_ACTIVITY", "dry run observed provider calls"
            )

        comparisons: list[dict[str, Any]] = []
        drift_reasons: list[str] = []
        blind_workloads: list[dict[str, Any]] = []
        assignments: dict[str, dict[str, str]] = {}
        for workload in normalized["workloads"]:
            workload_id = workload["workload_id"]
            baseline = arm_values[(workload_id, "SINGLE_DIRECT")]
            treatment = arm_values[(workload_id, "AUTO_ADAPTIVE")]
            fingerprints = {
                baseline["result"]["web_observability_fingerprint"],
                treatment["result"]["web_observability_fingerprint"],
                baseline["context"].frozen_corpus["observability_fingerprint"],
            }
            web_comparable = len(fingerprints) == 1
            if not web_comparable:
                drift_reasons.append(f"{workload_id}:web_observability_drift")
            comparisons.append(
                {
                    "workload_id": workload_id,
                    "workload_class": workload["workload_class"],
                    "baseline": _make_comparison_arm(
                        result=baseline["result"],
                        metrics=baseline["metrics"],
                        context=baseline["context"],
                        web_comparable=web_comparable,
                    ),
                    "treatment": _make_comparison_arm(
                        result=treatment["result"],
                        metrics=treatment["metrics"],
                        context=treatment["context"],
                        web_comparable=web_comparable,
                    ),
                }
            )
            first, second = workload["execution_order"]
            assignments[workload_id] = {"X": first, "Y": second}
            blind_workloads.append(
                {
                    "workload_id": workload_id,
                    "workload_class": workload["workload_class"],
                    "question": workload["request"]["question"],
                    "deliverable": workload["request"]["deliverable"],
                    "reports": [
                        {"label": "X", "report": arm_values[(workload_id, first)]["result"]["judge_report"]},
                        {"label": "Y", "report": arm_values[(workload_id, second)]["result"]["judge_report"]},
                    ],
                }
            )

        judge_rows: list[dict[str, Any]] = []
        normalized_judges: list[dict[str, Any]] = []
        if drift_reasons:
            comparability = "NONCOMPARABLE"
            projection = _no_decision_projection(
                "Material web-observability drift; blind judging was not run."
            )
        else:
            comparability = "COMPARABLE"
            package: dict[str, Any] = {
                "schema_version": "u4-blind-package.v1",
                "evaluation_id": execution_id,
                "workloads": blind_workloads,
                "rubric": normalized["judge_policy"]["rubric"],
                "network": False,
                "tools": [],
            }
            package["package_sha256"] = _blind_package_sha256(package)
            _validate_schema(package, _BLIND_SCHEMA)
            if _contains_arm_label(package):
                raise UtilityHarnessError(
                    "U4_BLINDING_LEAK", "blind package exposes an arm identity"
                )
            package_artifact = evaluation.write_atomic(
                "artifacts/blind-package.v1.json", package
            )
            judge_ids: set[str] = set()
            for index, judge in enumerate(self.judges, start=1):
                raw_judgment = _validate_judge_result(
                    judge(deepcopy(package)),
                    package_sha256=package["package_sha256"],
                    workload_ids=set(ids for ids in assignments),
                )
                judge_id = raw_judgment["judge_id"]
                if judge_id in judge_ids:
                    raise UtilityHarnessError(
                        "U4_JUDGE_ID_DUPLICATED", "the two blind judges must be independent"
                    )
                judge_ids.add(judge_id)
                artifact = evaluation.write_atomic(
                    f"artifacts/judges/judge-{index}.v1.json", raw_judgment
                )
                normalized_winners = {
                    workload_id: (
                        "TIE"
                        if label == "TIE"
                        else "BASELINE"
                        if assignments[workload_id][label] == "SINGLE_DIRECT"
                        else "TREATMENT"
                    )
                    for workload_id, label in raw_judgment["winners"].items()
                }
                normalized_judges.append(
                    {
                        "judge_id": judge_id,
                        "web_used": False,
                        "tools_used": [],
                        "winners": normalized_winners,
                    }
                )
                judge_rows.append(
                    {
                        "judge_id": judge_id,
                        "artifact": artifact,
                        "normalized_winners": normalized_winners,
                    }
                )
            evaluation.write_atomic(
                "artifacts/blind-assignment-after-judging.v1.json",
                {
                    "schema_version": "u4-blind-assignment.v1",
                    "package_sha256": package["package_sha256"],
                    "assignments": assignments,
                    "package_artifact": package_artifact,
                },
            )
            projection = evaluate_adaptive_utility(comparisons, normalized_judges)

        if comparability == "NONCOMPARABLE":
            decision = "NO_DECISION"
            status = "NONCOMPARABLE"
            reason = "Web observability drift made at least one paired workload noncomparable."
        elif execution_mode == "MECHANISM_DRY_RUN":
            decision = (
                "NO_DECISION" if projection["decision"] == "NO_DECISION" else "NOT_RUN_LIVE"
            )
            status = "MECHANISM_ONLY_COMPLETE"
            reason = (
                "The offline mechanism completed; its evaluator output is only a projection, not live utility evidence."
                if decision == "NOT_RUN_LIVE"
                else "The offline mechanism completed but the blind judges disagreed."
            )
        else:
            decision = projection["decision"]
            status = "LIVE_COMPLETE"
            reason = projection["reason"]
        rollout_default = (
            "AUTO_ADAPTIVE"
            if execution_mode == "LIVE_UTILITY" and decision == "USEFUL"
            else "SINGLE_DIRECT"
        )
        result = {
            "schema_version": "u4-utility-result.v1",
            "execution_id": execution_id,
            "execution_mode": execution_mode,
            "status": status,
            "plan": {
                "plan_id": normalized["plan_id"],
                "plan_sha256": normalized["plan_sha256"],
            },
            "u3_gate_sha256": u3_digest,
            "comparability": comparability,
            "noncomparability_reasons": sorted(drift_reasons),
            "decision": decision,
            "rollout_default": rollout_default,
            "reason": reason,
            "provider_calls_observed": total_provider_calls,
            "corpus_acquisitions": corpus_rows,
            "execution_order": execution_order,
            "arm_archives": archive_rows,
            "deterministic_metrics": metric_rows,
            "judge_policy": {
                "required_judges": 2,
                "disagreement": "NO_DECISION",
                "third_judge": "FORBIDDEN_UNDER_CURRENT_POLICY",
            },
            "judge_results": judge_rows,
            "evaluator_projection": projection,
        }
        _validate_schema(result, _RESULT_SCHEMA)
        evaluation.write_atomic("final/comparisons.v1.json", comparisons)
        evaluation.write_atomic("final/utility-result.v1.json", result)
        evaluation.append_event(
            "U4_EVALUATION_COMPLETED",
            {
                "execution_mode": execution_mode,
                "comparability": comparability,
                "decision": decision,
                "projection": projection["decision"],
            },
        )
        evaluation.seal()
        returned = deepcopy(result)
        returned["evaluation_archive"] = _archive_reference(evaluation)
        return returned


__all__ = [
    "ARMS",
    "EXECUTION_MODES",
    "U3PassReader",
    "UtilityArmContext",
    "UtilityArmDriver",
    "UtilityBlindJudge",
    "UtilityCorpusAcquirer",
    "UtilityCorpusContext",
    "UtilityHarness",
    "UtilityHarnessError",
    "WORKLOAD_CLASSES",
    "load_utility_plan",
    "u3_gate_sha256",
    "utility_plan_sha256",
    "validate_utility_plan",
]
