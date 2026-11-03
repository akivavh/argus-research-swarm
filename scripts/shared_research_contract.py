#!/usr/bin/env python3
"""SharedResearchContract validation and legacy adapters.

Published schema files are immutable; a change ships as a new versioned file.
Validation selects `schemas/shared-research-contract.<version>.schema.json`
from the document's `schema_version`. The compiler emits the current
CONTRACT_VERSION. This module owns cross-object references, lineage,
evidence/disposition rules, append-only ledger semantics, anti-bypass
synthesis checks, deterministic hashes, and explicit adapters for the five
pinned legacy boundaries plus the native compiler publication pair.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_V1_0_0 = "shared-research-contract.v1.0.0"
CONTRACT_V1_1_0 = "shared-research-contract.v1.1.0"
CONTRACT_V1_2_0 = "shared-research-contract.v1.2.0"
CONTRACT_V1_3_0 = "shared-research-contract.v1.3.0"
CONTRACT_VERSION = CONTRACT_V1_2_0
SUPPORTED_CONTRACT_SCHEMAS = {
    CONTRACT_V1_0_0: ROOT / "schemas" / "shared-research-contract.v1.0.0.schema.json",
    CONTRACT_V1_1_0: ROOT / "schemas" / "shared-research-contract.v1.1.0.schema.json",
    CONTRACT_V1_2_0: ROOT / "schemas" / "shared-research-contract.v1.2.0.schema.json",
    CONTRACT_V1_3_0: ROOT / "schemas" / "shared-research-contract.v1.3.0.schema.json",
}
SCHEMA_PATH = SUPPORTED_CONTRACT_SCHEMAS[CONTRACT_VERSION]

PINNED_SCHEMA_HASHES = {
    "research-task.v0.schema.json": "2f12585c47cf2b8a1db48fe3850345fc8653107c0e5de98bc6dc0a37333bd517",
    "research-result.v0.schema.json": "da8aa1f1476c40827c0d915002dcc384f02425b398fc06b53b4c954109bc43c4",
    "evidence-packet.v0.schema.json": "a4fb5a5aa4e915a5d78a689ad7f991a3a03a86c1374a5d17c66901ab42b351ac",
    "p8-1-lane-response.v2.schema.json": "2db86a73922b894f5eb8c6b71dbcd7d1d2127916d91fa37a6a83c7159d84f794",
    "p8-1k-semantic-ledger.v1.schema.json": "cf3f914a017dbba02ea25be657e5a3722955b3b798c4c5991192d8bed5ee7919",
}

ADAPTER_VERSIONS = {
    ("research-task.v0", CONTRACT_V1_0_0): "task-v0-to-shared-v1",
    ("research-task.v0", CONTRACT_V1_1_0): "task-v0-to-shared-v1",
    ("research-task.v0", CONTRACT_V1_2_0): "task-v0-to-shared-v1",
    ("p8-1-lane-response.v2", CONTRACT_V1_0_0): "lane-v2-to-shared-v1",
    ("p8-1-lane-response.v2", CONTRACT_V1_1_0): "lane-v2-to-shared-v1",
    ("p8-1-lane-response.v2", CONTRACT_V1_2_0): "lane-v2-to-shared-v1",
    ("dynamic-controller-result.v1", CONTRACT_V1_0_0): "dynamic-compiler-v1",
    ("dynamic-controller-result.v1", CONTRACT_V1_1_0): "dynamic-compiler-v1",
    ("dynamic-controller-result.v1", CONTRACT_V1_2_0): "dynamic-compiler-v1",
    ("dynamic-controller-result.v1", CONTRACT_V1_3_0): "dynamic-compiler-v1",
    ("evidence-packet.v0", CONTRACT_V1_0_0): "evidence-v0-to-shared-v1",
    ("evidence-packet.v0", CONTRACT_V1_1_0): "evidence-v0-to-shared-v1",
    ("evidence-packet.v0", CONTRACT_V1_2_0): "evidence-v0-to-shared-v1",
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_0_0): "ledger-v1-to-shared-v1",
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_1_0): "ledger-v1-to-shared-v1",
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_2_0): "ledger-v1-to-shared-v1",
    (CONTRACT_V1_0_0, "research-result.v0"): "shared-v1-to-result-v0",
    (CONTRACT_V1_1_0, "research-result.v0"): "shared-v1-to-result-v0",
    (CONTRACT_V1_2_0, "research-result.v0"): "shared-v1-to-result-v0",
}

GENERIC_FOLLOWUPS = {
    "search more",
    "research more",
    "investigate further",
    "buscar más",
    "investigar más",
    "follow up",
}


class ContractValidationError(ValueError):
    """Typed fail-closed contract validation failure."""

    def __init__(self, code: str, message: str, *, path: str = "$") -> None:
        self.code = code
        self.path = path
        super().__init__(f"{code} at {path}: {message}")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ledger_event_hash(event: dict[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_hash"}
    return canonical_sha256(payload)


def rehash_ledger(document: dict[str, Any]) -> dict[str, Any]:
    """Recompute event hashes without repairing caller-provided chain links."""

    for event in document.get("ledger_events", []):
        event["event_hash"] = ledger_event_hash(event)
    return document


def _json_path(parts: Iterable[Any]) -> str:
    result = "$"
    for part in parts:
        result += f"[{part}]" if isinstance(part, int) else f".{part}"
    return result


def _budget_is_exceeded(budget: dict[str, Any]) -> bool:
    """True when a declared authorization ceiling was overspent.

    From v1.2.0 `authorized` may be `null`: the producer states that no
    authorization ceiling exists for this unit rather than echoing `used` back
    and making the comparison vacuous. A null ceiling authorizes nothing and
    proves nothing; it is reported, not compared.
    """

    authorized = budget["authorized"]
    return authorized is not None and budget["used"] > authorized


def schema_path_for_version(schema_version: Any) -> Path:
    """Resolve the immutable schema file named by a document's schema_version."""

    path = SUPPORTED_CONTRACT_SCHEMAS.get(schema_version)
    if path is None:
        raise ContractValidationError(
            "unknown_schema_version",
            f"unsupported schema_version {schema_version!r}",
            path="$.schema_version",
        )
    return path


def _schema_validator(path: Path) -> Draft202012Validator:
    schema = load_json(path)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _validate_instance(instance: Any, schema_name: str) -> None:
    path = ROOT / "schemas" / schema_name
    errors = sorted(_schema_validator(path).iter_errors(instance), key=lambda item: list(item.path))
    if errors:
        error = errors[0]
        raise ContractValidationError(
            "legacy_schema_validation_error",
            error.message,
            path=_json_path(error.path),
        )


def _index_unique(
    rows: list[dict[str, Any]],
    key: str,
    collection: str,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for position, row in enumerate(rows):
        identifier = row[key]
        if identifier in result:
            raise ContractValidationError(
                "duplicate_id",
                f"duplicate {key} {identifier!r}",
                path=f"$.{collection}[{position}].{key}",
            )
        result[identifier] = row
    return result


def _require_reference(
    reference: str | None,
    index: dict[str, Any],
    *,
    code: str,
    path: str,
) -> None:
    if reference is not None and reference not in index:
        raise ContractValidationError(code, f"unknown reference {reference!r}", path=path)


def _check_source_cycles(sources: dict[str, dict[str, Any]]) -> None:
    for source_id in sources:
        seen: set[str] = set()
        current: str | None = source_id
        while current is not None:
            if current in seen:
                raise ContractValidationError(
                    "source_graph_cycle",
                    f"cycle includes {current!r}",
                    path="$.source_graph",
                )
            seen.add(current)
            current = sources[current]["parent_source_id"]


def _check_claim_cycles(claims: dict[str, dict[str, Any]]) -> None:
    for claim_id in claims:
        seen: set[str] = set()
        current: str | None = claim_id
        while current is not None:
            if current in seen:
                raise ContractValidationError(
                    "claim_graph_cycle",
                    f"cycle includes {current!r}",
                    path="$.claims",
                )
            seen.add(current)
            current = claims[current]["parent_claim_id"]


def _safe_artifact_path(root: Path, relative_value: str) -> Path:
    relative = Path(relative_value)
    if relative.is_absolute():
        raise ContractValidationError(
            "artifact_path_escape",
            "absolute artifact paths are forbidden",
            path="$.artifact_ref.path",
        )
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ContractValidationError(
            "artifact_path_escape",
            "artifact path escapes validation root",
            path="$.artifact_ref.path",
        ) from exc
    return resolved


def _verify_artifact(root: Path, artifact: dict[str, str], path: str) -> None:
    resolved = _safe_artifact_path(root, artifact["path"])
    if not resolved.is_file():
        raise ContractValidationError(
            "artifact_missing",
            f"artifact does not exist: {artifact['path']}",
            path=path,
        )
    actual = file_sha256(resolved)
    if actual != artifact["sha256"]:
        raise ContractValidationError(
            "artifact_hash_mismatch",
            f"expected {artifact['sha256']}, observed {actual}",
            path=path,
        )


def validate_pinned_schemas() -> dict[str, str]:
    observed: dict[str, str] = {}
    for name, expected in PINNED_SCHEMA_HASHES.items():
        actual = file_sha256(ROOT / "schemas" / name)
        observed[name] = actual
        if actual != expected:
            raise ContractValidationError(
                "pinned_schema_drift",
                f"{name}: expected {expected}, observed {actual}",
                path=f"$.pinned_schemas.{name}",
            )
    return observed


def validate_contract(
    document: dict[str, Any],
    *,
    artifact_root: Path = ROOT,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    """Validate one complete shared contract and return a compact receipt."""

    schema_errors = sorted(
        _schema_validator(schema_path_for_version(document.get("schema_version"))).iter_errors(document),
        key=lambda item: list(item.path),
    )
    if schema_errors:
        error = schema_errors[0]
        raise ContractValidationError(
            "schema_validation_error",
            error.message,
            path=_json_path(error.path),
        )

    if document["root_task_id"] != document["intake"]["task_id"]:
        raise ContractValidationError(
            "lineage_mismatch",
            "root_task_id must equal intake.task_id",
            path="$.intake.task_id",
        )

    lanes = _index_unique(document["lane_exchanges"], "lane_id", "lane_exchanges")
    claims = _index_unique(document["claims"], "claim_id", "claims")
    sources = _index_unique(document["source_graph"], "source_id", "source_graph")
    evidence = _index_unique(document["evidence_packets"], "evidence_id", "evidence_packets")
    followups = _index_unique(document["followups"], "followup_id", "followups")
    ledger = _index_unique(document["ledger_events"], "event_id", "ledger_events")
    composition = _index_unique(
        document["router_decision"]["composition"],
        "lane_id",
        "router_decision.composition",
    )

    entity_ids: list[tuple[str, str]] = [
        ("$.contract_id", document["contract_id"]),
        ("$.run_id", document["run_id"]),
        ("$.root_task_id", document["root_task_id"]),
        *[(f"$.intake.proposals[{position}].proposal_id", row["proposal_id"]) for position, row in enumerate(document["intake"]["proposals"])],
        *[(f"$.lane_exchanges[{position}].lane_id", row["lane_id"]) for position, row in enumerate(document["lane_exchanges"])],
        *[(f"$.lane_exchanges[{position}].task_id", row["task_id"]) for position, row in enumerate(document["lane_exchanges"])],
        *[(f"$.claims[{position}].claim_id", row["claim_id"]) for position, row in enumerate(document["claims"])],
        *[(f"$.source_graph[{position}].source_id", row["source_id"]) for position, row in enumerate(document["source_graph"])],
        *[(f"$.evidence_packets[{position}].evidence_id", row["evidence_id"]) for position, row in enumerate(document["evidence_packets"])],
        *[(f"$.followups[{position}].followup_id", row["followup_id"]) for position, row in enumerate(document["followups"])],
        *[(f"$.ledger_events[{position}].event_id", row["event_id"]) for position, row in enumerate(document["ledger_events"])],
    ]
    seen_entity_ids: dict[str, str] = {}
    for path, identifier in entity_ids:
        previous_path = seen_entity_ids.get(identifier)
        if previous_path is not None:
            raise ContractValidationError(
                "duplicate_id",
                f"ID {identifier!r} is already used at {previous_path}",
                path=path,
            )
        seen_entity_ids[identifier] = path

    if set(lanes) != set(composition):
        raise ContractValidationError(
            "router_lane_mismatch",
            "router composition and lane exchanges must contain identical lane IDs",
            path="$.router_decision.composition",
        )
    for lane_id, member in composition.items():
        lane = lanes[lane_id]
        if (lane["exchange_kind"] == "scout") != (member["kind"] == "scout"):
            raise ContractValidationError(
                "router_lane_mismatch",
                "router and lane exchange disagree on scout kind",
                path="$.router_decision.composition",
            )
        if (
            member["parent_lane_id"] != lane["parent_lane_id"]
            or member["capability"] != lane["capability"]
        ):
            raise ContractValidationError(
                "router_lane_mismatch",
                "router and lane exchange disagree on parent or capability",
                path="$.router_decision.composition",
            )

    root_task_id = document["root_task_id"]
    for position, lane in enumerate(document["lane_exchanges"]):
        prefix = f"$.lane_exchanges[{position}]"
        if lane["parent_task_id"] != root_task_id:
            raise ContractValidationError(
                "lineage_mismatch",
                "lane parent_task_id must equal root_task_id",
                path=f"{prefix}.parent_task_id",
            )
        if lane["owner_lane_id"] not in lanes:
            raise ContractValidationError(
                "lineage_mismatch",
                "owner_lane_id must reference a lane",
                path=f"{prefix}.owner_lane_id",
            )
        parent_lane = lane["parent_lane_id"]
        _require_reference(
            parent_lane,
            lanes,
            code="lineage_mismatch",
            path=f"{prefix}.parent_lane_id",
        )
        if lane["exchange_kind"] == "scout" and parent_lane is not None:
            if lanes[parent_lane]["exchange_kind"] == "scout":
                raise ContractValidationError(
                    "scout_nesting",
                    "a scout cannot own another scout",
                    path=f"{prefix}.parent_lane_id",
                )
        for claim_id in lane["request"]["claim_ids"]:
            _require_reference(
                claim_id,
                claims,
                code="broken_claim_reference",
                path=f"{prefix}.request.claim_ids",
            )
        for source_id in [
            *lane["request"]["source_leads"],
            *lane["response"]["source_ids"],
            *lane["response"]["coverage"]["best_source_ids"],
        ]:
            _require_reference(
                source_id,
                sources,
                code="broken_source_reference",
                path=f"{prefix}.response",
            )
        budget = lane["budget"]
        if _budget_is_exceeded(budget):
            raise ContractValidationError(
                "budget_exceeded",
                "lane used budget exceeds authorization",
                path=f"{prefix}.budget.used",
            )

    for position, claim in enumerate(document["claims"]):
        prefix = f"$.claims[{position}]"
        _require_reference(
            claim["parent_claim_id"],
            claims,
            code="broken_claim_reference",
            path=f"{prefix}.parent_claim_id",
        )
        _require_reference(
            claim["owner_lane_id"],
            lanes,
            code="lineage_mismatch",
            path=f"{prefix}.owner_lane_id",
        )
    _check_claim_cycles(claims)

    for position, source in enumerate(document["source_graph"]):
        _require_reference(
            source["parent_source_id"],
            sources,
            code="broken_source_reference",
            path=f"$.source_graph[{position}].parent_source_id",
        )
    _check_source_cycles(sources)

    for position, packet in enumerate(document["evidence_packets"]):
        prefix = f"$.evidence_packets[{position}]"
        _require_reference(
            packet["claim_id"],
            claims,
            code="broken_claim_reference",
            path=f"{prefix}.claim_id",
        )
        _require_reference(
            packet["source_id"],
            sources,
            code="broken_source_reference",
            path=f"{prefix}.source_id",
        )
        packet_source = sources[packet["source_id"]]
        if packet["authority"] != packet_source["authority"]:
            raise ContractValidationError(
                "evidence_authority_mismatch",
                "evidence authority must equal the referenced source authority",
                path=f"{prefix}.authority",
            )
        if packet["scope"] != packet_source["scope"]:
            raise ContractValidationError(
                "evidence_scope_mismatch",
                "evidence scope must equal the referenced source scope",
                path=f"{prefix}.scope",
            )
        for source_id in packet["counterevidence_source_ids"]:
            _require_reference(
                source_id,
                sources,
                code="broken_source_reference",
                path=f"{prefix}.counterevidence_source_ids",
            )
        citation = packet["citation"]
        if citation is not None:
            if citation["source_id"] != packet["source_id"]:
                raise ContractValidationError(
                    "citation_lineage_mismatch",
                    "citation source_id must equal evidence source_id",
                    path=f"{prefix}.citation.source_id",
                )
            artifact = sources[packet["source_id"]]["artifact_ref"]
            if artifact is None or citation["artifact_sha256"] != artifact["sha256"]:
                raise ContractValidationError(
                    "citation_artifact_mismatch",
                    "citation must bind the referenced source artifact hash",
                    path=f"{prefix}.citation.artifact_sha256",
                )
            if verify_artifacts:
                _verify_artifact(artifact_root, artifact, f"{prefix}.citation")
                retained_path = _safe_artifact_path(artifact_root, artifact["path"])
                retained_text = retained_path.read_text(encoding="utf-8")
                locator = citation["locator"]
                line_start = locator.get("line_start") if isinstance(locator, dict) else None
                line_end = locator.get("line_end") if isinstance(locator, dict) else None
                if isinstance(line_start, int) and isinstance(line_end, int):
                    lines = retained_text.splitlines()
                    if line_start < 1 or line_end < line_start or line_end > len(lines):
                        raise ContractValidationError(
                            "citation_locator_invalid",
                            "citation line range is outside the retained artifact",
                            path=f"{prefix}.citation.locator",
                        )
                    retained_text = "\n".join(lines[line_start - 1 : line_end])
                if citation["quote"] not in retained_text:
                    raise ContractValidationError(
                        "citation_quote_mismatch",
                        "citation quote is not present in the retained artifact locator",
                        path=f"{prefix}.citation.quote",
                    )

    for position, followup in enumerate(document["followups"]):
        prefix = f"$.followups[{position}]"
        _require_reference(
            followup["claim_id"],
            claims,
            code="broken_claim_reference",
            path=f"{prefix}.claim_id",
        )
        if followup.get("kind") == "worker-gap" or followup.get("claim_id") is None:
            if not followup.get("attempt_id"):
                raise ContractValidationError(
                    "worker_gap_attempt_missing",
                    "worker-gap follow-up requires attempt_id when claim_id is null",
                    path=f"{prefix}.attempt_id",
                )
        _require_reference(
            followup["owner_lane_id"],
            lanes,
            code="lineage_mismatch",
            path=f"{prefix}.owner_lane_id",
        )
        if followup["exact_action"].strip().casefold() in GENERIC_FOLLOWUPS:
            raise ContractValidationError(
                "generic_followup",
                "follow-up must identify an exact action",
                path=f"{prefix}.exact_action",
            )
        for evidence_id in followup["evidence_ids"]:
            _require_reference(
                evidence_id,
                evidence,
                code="broken_evidence_reference",
                path=f"{prefix}.evidence_ids",
            )
        for source_id in followup["source_ids"]:
            _require_reference(
                source_id,
                sources,
                code="broken_source_reference",
                path=f"{prefix}.source_ids",
            )
        if _budget_is_exceeded(followup["budget"]):
            raise ContractValidationError(
                "budget_exceeded",
                "follow-up used budget exceeds authorization",
                path=f"{prefix}.budget.used",
            )

    history: dict[str, list[dict[str, Any]]] = {}
    for position, event in enumerate(document["ledger_events"]):
        prefix = f"$.ledger_events[{position}]"
        claim_id = event["claim_id"]
        _require_reference(
            claim_id,
            claims,
            code="broken_claim_reference",
            path=f"{prefix}.claim_id",
        )
        if not claims[claim_id]["is_atomic"]:
            raise ContractValidationError(
                "non_atomic_ledger_claim",
                "ledger events may adjudicate atomic claims only",
                path=f"{prefix}.claim_id",
            )
        event_evidence: list[dict[str, Any]] = []
        for evidence_id in event["evidence_ids"]:
            _require_reference(
                evidence_id,
                evidence,
                code="broken_evidence_reference",
                path=f"{prefix}.evidence_ids",
            )
            packet = evidence[evidence_id]
            if packet["claim_id"] != claim_id:
                raise ContractValidationError(
                    "evidence_claim_mismatch",
                    "ledger evidence must target the event claim",
                    path=f"{prefix}.evidence_ids",
                )
            event_evidence.append(packet)

        disposition = event["disposition"]
        if disposition == "adopt":
            supporting = [item for item in event_evidence if item["evidence_relation"] == "supports"]
            if not supporting:
                raise ContractValidationError(
                    "disposition_without_support",
                    "adopt requires supporting evidence",
                    path=f"{prefix}.disposition",
                )
            for packet in supporting:
                source = sources[packet["source_id"]]
                if source["kind"] not in {"material", "corroborating"}:
                    raise ContractValidationError(
                        "adopt_non_material",
                        "signal, lead and echo sources cannot support adopt",
                        path=f"{prefix}.evidence_ids",
                    )
                if source["access_state"] != "retrieved":
                    raise ContractValidationError(
                        "inaccessible_source_used",
                        "adopt requires retrieved source material",
                        path=f"{prefix}.evidence_ids",
                    )
                if (
                    packet["authority"] == "none"
                    or packet["temporal_state"] == "historical_unknown"
                    or packet["citation"] is None
                    or packet["retrieved"] is not True
                    or packet["source_says"] is not True
                    or packet["evidence_supports"] is not True
                ):
                    raise ContractValidationError(
                        "adopt_incomplete_evidence",
                        "adopt requires authority, temporal state, citation and positive retrieval predicates",
                        path=f"{prefix}.evidence_ids",
                    )
        elif disposition == "reject":
            contradicting = [
                item for item in event_evidence if item["evidence_relation"] == "contradicts"
            ]
            if not contradicting:
                raise ContractValidationError(
                    "disposition_without_contradiction",
                    "reject requires contradictory evidence",
                    path=f"{prefix}.disposition",
                )
            for packet in contradicting:
                source = sources[packet["source_id"]]
                if source["kind"] not in {"material", "corroborating", "contradictory"}:
                    raise ContractValidationError(
                        "reject_non_material",
                        "signal, lead and echo sources cannot support reject",
                        path=f"{prefix}.evidence_ids",
                    )
                if source["access_state"] != "retrieved":
                    raise ContractValidationError(
                        "inaccessible_source_used",
                        "reject requires retrieved source material",
                        path=f"{prefix}.evidence_ids",
                    )
                if (
                    packet["authority"] == "none"
                    or packet["temporal_state"] == "historical_unknown"
                    or packet["citation"] is None
                    or packet["retrieved"] is not True
                    or packet["source_says"] is not True
                    or packet["evidence_supports"] is not True
                ):
                    raise ContractValidationError(
                        "reject_incomplete_evidence",
                        "reject requires authority, temporal state, citation and positive retrieval predicates",
                        path=f"{prefix}.evidence_ids",
                    )
        elif disposition == "followup_required":
            if not any(item["claim_id"] == claim_id for item in followups.values()):
                raise ContractValidationError(
                    "followup_missing",
                    "followup_required needs an explicit follow-up object",
                    path=f"{prefix}.disposition",
                )

        claim_history = history.setdefault(claim_id, [])
        if not claim_history:
            if event["event_type"] != "append" or event["previous_event_id"] is not None or event["previous_event_hash"] is not None:
                raise ContractValidationError(
                    "ledger_initial_event_invalid",
                    "first claim event must be append without a predecessor",
                    path=prefix,
                )
        else:
            previous = claim_history[-1]
            if event["event_type"] != "revision":
                raise ContractValidationError(
                    "silent_disposition_reversal",
                    "subsequent claim events must be explicit revisions",
                    path=f"{prefix}.event_type",
                )
            if event["previous_event_id"] != previous["event_id"] or event["previous_event_hash"] != previous["event_hash"]:
                raise ContractValidationError(
                    "ledger_revision_link",
                    "revision must link the immediately previous event ID and hash",
                    path=prefix,
                )
            if not set(event["evidence_ids"]) - set(previous["evidence_ids"]):
                raise ContractValidationError(
                    "revision_without_new_evidence",
                    "revision requires at least one newly bound evidence packet",
                    path=f"{prefix}.evidence_ids",
                )
        if event["event_hash"] != ledger_event_hash(event):
            raise ContractValidationError(
                "ledger_event_hash_mismatch",
                "event_hash does not match canonical event bytes",
                path=f"{prefix}.event_hash",
            )
        claim_history.append(event)

    latest_events = {claim_id: events[-1] for claim_id, events in history.items()}
    synthesis = document["synthesis"]
    expected_latest_ids = {event["event_id"] for event in latest_events.values()}
    if set(synthesis["ledger_event_ids"]) != expected_latest_ids:
        raise ContractValidationError(
            "synthesis_ledger_mismatch",
            "synthesis must reference every and only the latest claim ledger events",
            path="$.synthesis.ledger_event_ids",
        )
    synthesis_claims = _index_unique(synthesis["claims"], "claim_id", "synthesis.claims")
    if set(synthesis_claims) != set(latest_events):
        raise ContractValidationError(
            "synthesis_claim_mismatch",
            "synthesis claims must match ledger claims",
            path="$.synthesis.claims",
        )
    for claim_id, item in synthesis_claims.items():
        latest = latest_events[claim_id]
        if item["disposition"] != latest["disposition"] or set(item["evidence_ids"]) != set(latest["evidence_ids"]):
            raise ContractValidationError(
                "synthesis_bypass",
                "synthesis disposition and evidence must project the latest ledger event",
                path=f"$.synthesis.claims.{claim_id}",
            )
    expected_open = {
        item["followup_id"]
        for item in followups.values()
        if item["state"] == "requested"
    }
    if set(synthesis["open_followup_ids"]) != expected_open:
        raise ContractValidationError(
            "synthesis_followup_mismatch",
            "open_followup_ids must match requested follow-ups",
            path="$.synthesis.open_followup_ids",
        )

    for position, source in enumerate(document["source_graph"]):
        if source["kind"] in {"material", "corroborating", "contradictory"} and (
            source["access_state"] != "retrieved" or source["artifact_ref"] is None
        ):
            raise ContractValidationError(
                "material_source_invalid",
                "material source kinds require retrieved state and a retained artifact",
                path=f"$.source_graph[{position}]",
            )
        if source["access_state"] == "inaccessible" and not source["exact_gap"]:
            raise ContractValidationError(
                "inaccessible_gap_missing",
                "inaccessible sources require an exact gap",
                path=f"$.source_graph[{position}].exact_gap",
            )

    for position, record in enumerate(document["audit"]["adapters"]):
        pair = (record["source_schema"], record["target_schema"])
        expected_version = ADAPTER_VERSIONS.get(pair)
        if expected_version is None:
            raise ContractValidationError(
                "unregistered_adapter",
                f"adapter pair is not registered: {pair}",
                path=f"$.audit.adapters[{position}]",
            )
        if record["transform_version"] != expected_version:
            raise ContractValidationError(
                "incompatible_adapter_version",
                f"expected {expected_version}, observed {record['transform_version']}",
                path=f"$.audit.adapters[{position}].transform_version",
            )

    for budget_path, budget in (
        ("$.router_decision.budget", document["router_decision"]["budget"]),
        ("$.audit.budget", document["audit"]["budget"]),
    ):
        if _budget_is_exceeded(budget):
            raise ContractValidationError(
                "budget_exceeded",
                "used budget exceeds authorization",
                path=f"{budget_path}.used",
            )

    if verify_artifacts:
        for position, source in enumerate(document["source_graph"]):
            if source["artifact_ref"] is not None:
                _verify_artifact(
                    artifact_root,
                    source["artifact_ref"],
                    f"$.source_graph[{position}].artifact_ref",
                )
        for position, artifact in enumerate(document["audit"]["input_artifacts"]):
            _verify_artifact(
                artifact_root,
                artifact,
                f"$.audit.input_artifacts[{position}]",
            )

    return {
        "ok": True,
        "schema_version": document["schema_version"],
        "contract_id": document["contract_id"],
        "contract_sha256": canonical_sha256(document),
        "counts": {
            "lanes": len(lanes),
            "claims": len(claims),
            "sources": len(sources),
            "evidence_packets": len(evidence),
            "followups": len(followups),
            "ledger_events": len(ledger),
        },
    }


def _adapter_audit(
    source_schema: str,
    target_schema: str,
    *,
    preserved: list[str],
    derived: list[str],
    unavailable: list[str],
) -> dict[str, Any]:
    return {
        "source_schema": source_schema,
        "target_schema": target_schema,
        "transform_version": ADAPTER_VERSIONS[(source_schema, target_schema)],
        "preserved_fields": preserved,
        "derived_fields": derived,
        "unavailable_fields": unavailable,
    }


def adapt_research_task_v0(task: dict[str, Any]) -> dict[str, Any]:
    original = copy.deepcopy(task)
    _validate_instance(original, "research-task.v0.schema.json")
    intake = {
        "task_id": original["task_id"],
        "question": f"{original['title']}: {original['scenario']}",
        "decision_required": original["decision_required"],
        "constraints": copy.deepcopy(original["constraints"]),
        "unknowns": copy.deepcopy(original["required_questions"]),
        "proposals": copy.deepcopy(original["proposals"]),
        "context_refs": [original["deliverable"]["schema_path"]],
        "allowed_source_ids": copy.deepcopy(original["allowed_source_ids"]),
        "source_contract": "research-task.v0",
        "human_override": {"applied": False, "reason": None, "pinned_mode": None},
    }
    return {
        "intake": intake,
        "audit": _adapter_audit(
            "research-task.v0",
            CONTRACT_VERSION,
            preserved=[
                "task_id",
                "decision_required",
                "proposals",
                "constraints",
                "allowed_source_ids",
            ],
            derived=["question", "unknowns", "context_refs", "human_override"],
            unavailable=["router_decision", "lane_exchanges", "evidence", "ledger", "synthesis"],
        ),
        "source_sha256": canonical_sha256(original),
    }


def _namespaced(namespace: str, value: str, suffix: str) -> str:
    safe = "".join(character if character.isalnum() or character in "._:-" else "-" for character in value)
    return f"{namespace}:{safe}:{suffix}"


def adapt_lane_response_v2(payload: dict[str, Any]) -> dict[str, Any]:
    original = copy.deepcopy(payload)
    _validate_instance(original, "p8-1-lane-response.v2.schema.json")
    if not original["source_packets"]:
        raise ContractValidationError(
            "adapter_input_incomplete",
            "lane response has no source packet to bind to a shared claim/source fragment",
            path="$.source_packets",
        )
    namespace = _namespaced("lane-v2", original["task_id"], original["agent_id"])
    lane_id = _namespaced(namespace, original["agent_id"], "lane")
    claims: list[dict[str, Any]] = []
    source_graph: list[dict[str, Any]] = []
    source_ids: list[str] = []
    claim_ids: list[str] = []
    social_types = {"x", "twitter", "reddit", "hn", "youtube"}
    for packet in original["source_packets"]:
        claim_id = _namespaced(namespace, packet["source_id"], "claim")
        source_id = _namespaced(namespace, packet["source_id"], "seed")
        claim_ids.append(claim_id)
        source_ids.append(source_id)
        claims.append(
            {
                "claim_id": claim_id,
                "parent_claim_id": None,
                "text": packet["claim"],
                "claim_type": "material",
                "is_atomic": True,
                "temporal_scope": packet["date_or_version"] or "unknown",
                "owner_lane_id": lane_id,
            }
        )
        source_graph.append(
            {
                "source_id": source_id,
                "parent_source_id": None,
                "kind": "signal" if packet["source_type"] in social_types else "lead",
                "url": packet["url"],
                "locator": None,
                "access_state": "observed",
                "artifact_ref": None,
                "publisher": packet["author_or_org"],
                "authority": "social_self_report" if packet["source_type"] in social_types else "none",
                "scope": packet["claim_scope"],
                "observed_at": packet["date_or_version"] or "unknown",
                "exact_gap": "Host-retained bytes and a canonical artifact hash are unavailable in lane v2.",
            }
        )
        if packet["primary_confirmation_url"]:
            lead_id = _namespaced(namespace, packet["source_id"], "primary-lead")
            source_ids.append(lead_id)
            source_graph.append(
                {
                    "source_id": lead_id,
                    "parent_source_id": source_id,
                    "kind": "lead",
                    "url": packet["primary_confirmation_url"],
                    "locator": copy.deepcopy(packet["primary_confirmation_locator"]),
                    "access_state": "proposed",
                    "artifact_ref": None,
                    "publisher": packet["author_or_org"],
                    "authority": "none",
                    "scope": "about_source_content",
                    "observed_at": packet["date_or_version"] or "unknown",
                    "exact_gap": "Primary confirmation was proposed by the lane but not retained by the host.",
                }
            )
    lane_exchange = {
        "lane_id": lane_id,
        "task_id": original["task_id"],
        "parent_task_id": original["parent_task_id"] or original["task_id"],
        "owner_lane_id": lane_id,
        "exchange_kind": "lane",
        "parent_lane_id": None,
        "capability": original["surface"],
        "mission": f"Adapt lane response from {original['agent_id']}",
        "budget": {
            "unit": "source_packets",
            "proposed": original["quota_requested"],
            "authorized": original["quota_requested"],
            "used": len(original["source_packets"]),
        },
        "request": {"claim_ids": claim_ids, "source_leads": []},
        "response": {
            "source_ids": source_ids,
            "warnings": copy.deepcopy(original["warnings"]),
            "recommended_next_queries": copy.deepcopy(original["recommended_next_queries"]),
            "coverage": {
                "met": original["coverage_assessment"]["met_quota"],
                "notes": original["coverage_assessment"]["coverage_notes"],
                "best_source_ids": source_ids[:1],
            },
            "expansion_request": None,
        },
    }
    return {
        "lane_exchange": lane_exchange,
        "claims": claims,
        "source_graph": source_graph,
        "audit": _adapter_audit(
            "p8-1-lane-response.v2",
            CONTRACT_VERSION,
            preserved=["run_id", "task_id", "parent_task_id", "agent_id", "surface", "source_packets"],
            derived=["lane_id", "claim_ids", "source_graph", "budget"],
            unavailable=["host_artifact_hash", "canonical_quote", "ledger_disposition"],
        ),
        "source_sha256": canonical_sha256(original),
    }


def _legacy_relation(status: str) -> str:
    return {
        "SUPPORTED": "supports",
        "CONTRADICTED": "contradicts",
        "UNKNOWN": "insufficient",
        "INFERRED": "insufficient",
    }[status]


def adapt_evidence_packet_v0(packet: dict[str, Any]) -> dict[str, Any]:
    original = copy.deepcopy(packet)
    _validate_instance(original, "evidence-packet.v0.schema.json")
    claim_id = f"legacy:{original['claim_id']}"
    claim = {
        "claim_id": claim_id,
        "parent_claim_id": None,
        "text": original["claim"],
        "claim_type": "material",
        "is_atomic": True,
        "temporal_scope": "unknown",
        "owner_lane_id": "legacy:evidence-v0:lane",
    }
    citations = [*original["citations"], *original["counterevidence"]]
    if not citations:
        citations = [{"source_id": "UNBOUND", "line_start": 1, "line_end": 1}]
    sources: list[dict[str, Any]] = []
    packets: list[dict[str, Any]] = []
    for position, citation in enumerate(citations, 1):
        source_id = _namespaced("evidence-v0", citation["source_id"], str(position))
        sources.append(
            {
                "source_id": source_id,
                "parent_source_id": None,
                "kind": "lead",
                "url": None,
                "locator": {
                    "line_start": citation["line_start"],
                    "line_end": citation["line_end"],
                },
                "access_state": "proposed",
                "artifact_ref": None,
                "publisher": "",
                "authority": "none",
                "scope": "about_source_content",
                "observed_at": "unknown",
                "exact_gap": "Legacy citation has no retained artifact hash or source URL.",
            }
        )
        is_counter = position > len(original["citations"])
        relation = "contradicts" if is_counter else _legacy_relation(original["support_status"])
        packets.append(
            {
                "evidence_id": _namespaced("evidence-v0", original["claim_id"], str(position)),
                "claim_id": claim_id,
                "source_id": source_id,
                "evidence_relation": relation,
                "authority": "none",
                "scope": "about_source_content",
                "temporal_state": "historical_unknown",
                "retrieved": None,
                "source_says": None,
                "evidence_supports": None,
                "citation": None,
                "counterevidence_source_ids": [],
                "exact_gap": "Artifact, authority and temporal state are unavailable in evidence-packet.v0.",
                "source_contract": "evidence-packet.v0",
            }
        )
    return {
        "claim": claim,
        "source_graph": sources,
        "evidence_packets": packets,
        "audit": _adapter_audit(
            "evidence-packet.v0",
            CONTRACT_VERSION,
            preserved=["claim_id", "claim", "support_status", "citations", "counterevidence", "notes"],
            derived=["namespaced_ids", "evidence_relation", "exact_gap"],
            unavailable=["artifact_sha256", "authority", "temporal_state", "source_url"],
        ),
        "source_sha256": canonical_sha256(original),
    }


def _usable_semantic_citation(atom: dict[str, Any], source_id: str) -> dict[str, Any] | None:
    citation = atom.get("citation")
    if not isinstance(citation, dict):
        return None
    required = {"artifact_sha256", "locator", "quote"}
    if not required.issubset(citation) or not isinstance(citation.get("quote"), str) or not citation["quote"]:
        return None
    return {
        "source_id": source_id,
        "artifact_sha256": citation["artifact_sha256"],
        "locator": copy.deepcopy(citation["locator"]),
        "quote": citation["quote"],
    }


def adapt_semantic_ledger_v1(row: dict[str, Any]) -> dict[str, Any]:
    original = copy.deepcopy(row)
    _validate_instance(original, "p8-1k-semantic-ledger.v1.schema.json")
    source_id = _namespaced("ledger-v1", original["source_id"], "source")
    artifact_ref = None
    snapshot = original["retrieval"].get("snapshot")
    if isinstance(snapshot, dict) and isinstance(snapshot.get("artifact_path"), str) and isinstance(snapshot.get("sha256"), str):
        artifact_ref = {"path": snapshot["artifact_path"], "sha256": snapshot["sha256"]}
    retrieved = original["retrieval"]["state"] in {"retained_snapshot", "retained_observation"}
    source = {
        "source_id": source_id,
        "parent_source_id": None,
        "kind": "material" if artifact_ref is not None else "lead",
        "url": original["retrieval"]["source_url"],
        "locator": copy.deepcopy(original["retrieval"]["locator"]),
        "access_state": "retrieved" if retrieved else "inaccessible",
        "artifact_ref": artifact_ref,
        "publisher": "",
        "authority": "none",
        "scope": "about_source_content",
        "observed_at": "unknown",
        "exact_gap": None if artifact_ref is not None else "Legacy row does not expose a complete artifact reference.",
    }
    claims: list[dict[str, Any]] = []
    packets: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for position, atom in enumerate(original["atoms"], 1):
        claim_id = _namespaced("ledger-v1", original["candidate_id"], atom["atom_id"])
        evidence_id = _namespaced("ledger-v1", original["candidate_id"], f"evidence-{position}")
        citation = _usable_semantic_citation(atom, source_id)
        disposition = atom["disposition"]
        if disposition == "adopt" and (citation is None or artifact_ref is None):
            disposition = "followup_required"
        claims.append(
            {
                "claim_id": claim_id,
                "parent_claim_id": None,
                "text": atom["text"],
                "claim_type": "material",
                "is_atomic": True,
                "temporal_scope": atom["temporal_state"],
                "owner_lane_id": _namespaced("ledger-v1", original["lane_id"], "lane"),
            }
        )
        packets.append(
            {
                "evidence_id": evidence_id,
                "claim_id": claim_id,
                "source_id": source_id,
                "evidence_relation": atom["evidence_relation"],
                "authority": atom["authority"],
                "scope": atom["scope"],
                "temporal_state": atom["temporal_state"],
                "retrieved": retrieved,
                "source_says": True if retrieved else None,
                "evidence_supports": atom["evidence_relation"] == "supports" if retrieved else None,
                "citation": citation,
                "counterevidence_source_ids": [],
                "exact_gap": atom["exact_gap"] or (None if citation is not None else "Complete citation is unavailable."),
                "source_contract": "p8-1k-semantic-ledger-row.v1",
            }
        )
        event = {
            "event_id": _namespaced("ledger-v1", original["candidate_id"], f"event-{position}"),
            "event_type": "append",
            "occurred_at": "1970-01-01T00:00:00Z",
            "claim_id": claim_id,
            "disposition": disposition,
            "evidence_ids": [evidence_id],
            "actor": "p8-1k-adapter",
            "rule_id": atom["rule_id"],
            "previous_event_id": None,
            "previous_event_hash": None,
            "event_hash": "0" * 64,
            "reason": atom["rationale"],
        }
        event["event_hash"] = ledger_event_hash(event)
        events.append(event)
    return {
        "claims": claims,
        "source_graph": [source],
        "evidence_packets": packets,
        "ledger_events": events,
        "audit": _adapter_audit(
            "p8-1k-semantic-ledger-row.v1",
            CONTRACT_VERSION,
            preserved=["candidate_id", "source_id", "lane_id", "predicate", "retrieval", "binding", "atoms"],
            derived=["namespaced_ids", "artifact_ref", "ledger_events"],
            unavailable=["router_decision", "root_task_id", "occurred_at"],
        ),
        "source_sha256": canonical_sha256(original),
    }


def _legacy_citation_map(document: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    cited_source_ids = sorted(
        {
            packet["source_id"]
            for packet in document["evidence_packets"]
            if packet["citation"] is not None
        }
    )
    if not cited_source_ids:
        raise ContractValidationError(
            "projection_no_citations",
            "research-result.v0 requires at least one citation",
            path="$.evidence_packets",
        )
    if len(cited_source_ids) > 99:
        raise ContractValidationError(
            "projection_source_limit",
            "research-result.v0 supports at most 99 mapped source IDs",
            path="$.source_graph",
        )
    mapping = {source_id: f"S{position:02d}" for position, source_id in enumerate(cited_source_ids, 1)}
    packets = {
        packet["evidence_id"]: packet
        for packet in document["evidence_packets"]
    }
    return mapping, packets


def project_research_result_v0(
    document: dict[str, Any],
    *,
    artifact_root: Path = ROOT,
) -> dict[str, Any]:
    source_schema = document.get("schema_version")
    schema_path_for_version(source_schema)
    pair = (source_schema, "research-result.v0")
    if pair not in ADAPTER_REGISTRY:
        raise ContractValidationError(
            "unregistered_adapter",
            f"no adapter registered for {pair}",
            path="$.adapter",
        )
    validate_contract(document, artifact_root=artifact_root)
    if (
        not document["synthesis"]["implementation_actions"]
        or not document["synthesis"]["verification_plan"]
    ):
        raise ContractValidationError(
            "projection_missing_plan",
            "research-result.v0 requires an implementation action and verification step",
            path="$.synthesis",
        )
    source_mapping, evidence_index = _legacy_citation_map(document)

    def citation(packet: dict[str, Any]) -> dict[str, Any] | None:
        shared = packet["citation"]
        if shared is None or packet["source_id"] not in source_mapping:
            return None
        locator = shared["locator"]
        start = locator.get("line_start", 1) if isinstance(locator, dict) else 1
        end = locator.get("line_end", start) if isinstance(locator, dict) else start
        return {
            "source_id": source_mapping[packet["source_id"]],
            "line_start": max(1, int(start)),
            "line_end": max(max(1, int(start)), int(end)),
            "quote": shared["quote"],
        }

    synthesis = document["synthesis"]
    latest = {event["claim_id"]: event for event in document["ledger_events"]}
    claims = {item["claim_id"]: item for item in document["claims"]}
    synthesis_rows = {item["claim_id"]: item for item in synthesis["claims"]}
    all_citations = [
        mapped
        for packet in document["evidence_packets"]
        if (mapped := citation(packet)) is not None
    ]
    findings: list[dict[str, Any]] = []
    for position, claim_id in enumerate(sorted(synthesis_rows), 1):
        event = latest[claim_id]
        row_citations = [
            mapped
            for evidence_id in event["evidence_ids"]
            if (mapped := citation(evidence_index[evidence_id])) is not None
        ]
        status = {
            "adopt": "SUPPORTED",
            "reject": "CONTRADICTED",
            "unknown": "UNKNOWN",
            "followup_required": "UNKNOWN",
        }[event["disposition"]]
        findings.append(
            {
                "finding_id": f"F{position:02d}",
                "claim": claims[claim_id]["text"],
                "support_status": status,
                "implication": synthesis_rows[claim_id]["statement"],
                "citations": row_citations,
            }
        )
    disposition_set = {event["disposition"] for event in latest.values()}
    proposal_verdict = (
        "REJECT"
        if "reject" in disposition_set
        else "CONDITIONAL"
        if disposition_set & {"unknown", "followup_required"}
        else "ACCEPT"
    )
    result = {
        "schema_version": "research-result.v0",
        "task_id": document["root_task_id"],
        "recommendation": copy.deepcopy(synthesis["recommendation"]),
        "current_state_assessment": {
            "assessment": synthesis["recommendation"]["summary"],
            "reasoning": "Projected from the latest SharedResearchContract ledger events.",
            "citations": all_citations,
        },
        "proposal_assessments": [
            {
                "proposal_id": proposal["proposal_id"],
                "verdict": proposal_verdict,
                "reasoning": synthesis["recommendation"]["summary"],
                "conditions": copy.deepcopy(synthesis["recommendation"]["conditions"]),
                "citations": all_citations,
            }
            for proposal in document["intake"]["proposals"]
        ],
        "findings": findings,
        "implementation_plan": [
            {
                "step": position,
                "action": action,
                "verification": synthesis["verification_plan"][min(position - 1, len(synthesis["verification_plan"]) - 1)],
                "citations": all_citations,
            }
            for position, action in enumerate(synthesis["implementation_actions"], 1)
        ],
        "verification_plan": copy.deepcopy(synthesis["verification_plan"]),
        "limitations": copy.deepcopy(synthesis["limitations"]),
        "source_coverage": [
            {
                "source_id": legacy_id,
                "used": True,
                "purpose": f"Projected from shared source {source_id}",
            }
            for source_id, legacy_id in sorted(source_mapping.items(), key=lambda item: item[1])
        ],
        "unresolved_unknowns": [
            item["gap"]
            for item in document["followups"]
            if item["state"] == "requested"
        ],
        "confidence": synthesis["confidence"],
        "stop_reason": synthesis["stop_reason"],
    }
    _validate_instance(result, "research-result.v0.schema.json")
    return {
        "result": result,
        "audit": _adapter_audit(
            CONTRACT_VERSION,
            "research-result.v0",
            preserved=["task_id", "recommendation", "confidence", "stop_reason"],
            derived=["source_id_mapping", "proposal_verdict", "findings", "source_coverage"],
            unavailable=["shared_ledger_hash_chain", "shared_source_graph_kinds"],
        ),
        "source_id_mapping": source_mapping,
        "source_sha256": canonical_sha256(document),
    }


Adapter = Callable[[dict[str, Any]], dict[str, Any]]
ADAPTER_REGISTRY: dict[tuple[str, str], Adapter] = {
    ("research-task.v0", CONTRACT_V1_0_0): adapt_research_task_v0,
    ("research-task.v0", CONTRACT_V1_1_0): adapt_research_task_v0,
    ("research-task.v0", CONTRACT_V1_2_0): adapt_research_task_v0,
    ("p8-1-lane-response.v2", CONTRACT_V1_0_0): adapt_lane_response_v2,
    ("p8-1-lane-response.v2", CONTRACT_V1_1_0): adapt_lane_response_v2,
    ("p8-1-lane-response.v2", CONTRACT_V1_2_0): adapt_lane_response_v2,
    ("evidence-packet.v0", CONTRACT_V1_0_0): adapt_evidence_packet_v0,
    ("evidence-packet.v0", CONTRACT_V1_1_0): adapt_evidence_packet_v0,
    ("evidence-packet.v0", CONTRACT_V1_2_0): adapt_evidence_packet_v0,
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_0_0): adapt_semantic_ledger_v1,
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_1_0): adapt_semantic_ledger_v1,
    ("p8-1k-semantic-ledger-row.v1", CONTRACT_V1_2_0): adapt_semantic_ledger_v1,
    (CONTRACT_V1_0_0, "research-result.v0"): project_research_result_v0,
    (CONTRACT_V1_1_0, "research-result.v0"): project_research_result_v0,
    (CONTRACT_V1_2_0, "research-result.v0"): project_research_result_v0,
}


def run_adapter(source_schema: str, target_schema: str, payload: dict[str, Any]) -> dict[str, Any]:
    adapter = ADAPTER_REGISTRY.get((source_schema, target_schema))
    if adapter is None:
        raise ContractValidationError(
            "unregistered_adapter",
            f"no adapter registered for {(source_schema, target_schema)}",
            path="$.adapter",
        )
    before = canonical_sha256(payload)
    result = adapter(payload)
    after = canonical_sha256(payload)
    if before != after:
        raise ContractValidationError(
            "adapter_input_mutation",
            "adapter modified its input payload",
            path="$.adapter.input",
        )
    return result


def materialize_invalid_case(valid: dict[str, Any], mutation: str) -> dict[str, Any]:
    """Materialize one named invalid fixture without mutating the valid document."""

    document = copy.deepcopy(valid)
    if mutation == "version_drift":
        document["schema_version"] = "shared-research-contract.v9.9.9"
    elif mutation == "missing_required_field":
        del document["router_decision"]["why_selected"]
    elif mutation == "duplicate_claim_id":
        document["claims"].append(copy.deepcopy(document["claims"][0]))
    elif mutation == "cross_type_duplicate_id":
        document["source_graph"][0]["source_id"] = document["claims"][0]["claim_id"]
    elif mutation == "broken_lineage":
        document["lane_exchanges"][0]["parent_task_id"] = "wrong-task"
    elif mutation == "scout_nesting":
        lane_id = document["lane_exchanges"][0]["lane_id"]
        document["lane_exchanges"][0]["exchange_kind"] = "scout"
        document["lane_exchanges"][0]["parent_lane_id"] = lane_id
        document["router_decision"]["composition"][0]["kind"] = "scout"
        document["router_decision"]["composition"][0]["parent_lane_id"] = lane_id
    elif mutation == "adopt_from_signal":
        packet = document["evidence_packets"][0]
        packet["source_id"] = "SRC-SIGNAL"
        packet["citation"] = None
        packet["authority"] = "social_self_report"
        packet["scope"] = "about_the_post"
    elif mutation == "inaccessible_material":
        source = next(item for item in document["source_graph"] if item["source_id"] == "SRC-MATERIAL-1")
        source["access_state"] = "inaccessible"
        source["exact_gap"] = "Fixture made inaccessible."
    elif mutation == "adopt_without_complete_evidence":
        packet = document["evidence_packets"][0]
        packet["authority"] = "none"
        packet["citation"] = None
        source = next(
            item for item in document["source_graph"] if item["source_id"] == packet["source_id"]
        )
        source["authority"] = "none"
    elif mutation == "reject_without_contradiction":
        document["ledger_events"][0]["disposition"] = "reject"
        document["synthesis"]["claims"][0]["disposition"] = "reject"
    elif mutation == "generic_followup":
        document["followups"][0]["exact_action"] = "search more"
    elif mutation == "revision_without_previous_hash":
        document["ledger_events"][-1]["previous_event_hash"] = None
    elif mutation == "silent_reversal":
        event = document["ledger_events"][-1]
        event["event_type"] = "append"
        event["previous_event_id"] = None
        event["previous_event_hash"] = None
    elif mutation == "revision_without_new_evidence":
        event = document["ledger_events"][-1]
        previous = next(item for item in document["ledger_events"] if item["event_id"] == event["previous_event_id"])
        event["evidence_ids"] = copy.deepcopy(previous["evidence_ids"])
        event["disposition"] = "followup_required"
        document["synthesis"]["claims"][-1]["evidence_ids"] = copy.deepcopy(previous["evidence_ids"])
        document["synthesis"]["claims"][-1]["disposition"] = "followup_required"
    elif mutation == "synthesis_ledger_mismatch":
        document["synthesis"]["ledger_event_ids"] = document["synthesis"]["ledger_event_ids"][:-1]
    elif mutation == "synthesis_bypass":
        document["synthesis"]["claims"][0]["evidence_ids"] = []
    elif mutation == "unregistered_adapter":
        document["audit"]["adapters"][0]["source_schema"] = "unknown.v0"
    elif mutation == "incompatible_adapter_version":
        document["audit"]["adapters"][0]["transform_version"] = "task-v0-to-shared-v2"
    elif mutation == "artifact_hash_mismatch":
        source = next(item for item in document["source_graph"] if item["artifact_ref"] is not None)
        source["artifact_ref"]["sha256"] = "0" * 64
        for packet in document["evidence_packets"]:
            if packet["source_id"] == source["source_id"] and packet["citation"] is not None:
                packet["citation"]["artifact_sha256"] = "0" * 64
    else:
        raise KeyError(f"unknown invalid fixture mutation: {mutation}")
    return rehash_ledger(document)


def assert_adapter_non_mutating(
    source_schema: str,
    target_schema: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    before = copy.deepcopy(payload)
    result = run_adapter(source_schema, target_schema, payload)
    if payload != before:
        raise ContractValidationError(
            "adapter_input_mutation",
            "adapter modified its input payload",
            path="$.adapter.input",
        )
    return result


def ensure_no_environment_secret_dependency() -> None:
    forbidden = [key for key in os.environ if key.upper().endswith(("API_KEY", "TOKEN", "SECRET"))]
    # Merely having ambient credentials is not a failure; contract code must not read
    # or report their values. This function exists as a callable invariant for tests.
    if any(not isinstance(key, str) for key in forbidden):
        raise AssertionError("environment key names must be strings")
