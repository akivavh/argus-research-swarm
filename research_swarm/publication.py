"""One publication function for live finalization and sealed-run replay."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contracts.compiler import (
    client_selected_representable_result,
    compile_shared_contract,
)
from .controller import ControllerResult
from .engine_identity import capture_engine_identity, receipt_engine


@dataclass(frozen=True)
class VerifiedReplayOrigin:
    """Caller-supplied recorded seal digest. Never hashed from the copy itself."""

    seal_sha256: str
    origin_kind: str = "catalog_matched"


@dataclass
class PublicationResult:
    contract_document: dict[str, Any] | None
    contract_kind: str | None
    omitted: dict[str, list[Any]]
    warnings: list[str] = field(default_factory=list)
    full_compile_error: dict[str, str] | None = None
    subset_compile_error: dict[str, str] | None = None
    contract_fallback_error: dict[str, Any] | None = None
    derived_from_seal: dict[str, Any] | None = None
    synthesis_claims: int = 0


def _empty_omitted() -> dict[str, list[Any]]:
    return {
        "omitted_claims": [],
        "omitted_packets": [],
        "omitted_sources": [],
        "rebound_packets": [],
        "downgraded_claims": [],
    }


def _normalize_omitted(omitted: Any) -> dict[str, list[Any]]:
    if isinstance(omitted, Mapping) and "omitted_claims" in omitted:
        payload = _empty_omitted()
        payload["omitted_claims"] = [str(item) for item in omitted.get("omitted_claims") or []]
        payload["omitted_packets"] = [
            dict(row) if isinstance(row, Mapping) else {"evidence_id": row}
            for row in omitted.get("omitted_packets") or []
        ]
        payload["omitted_sources"] = [
            dict(row) if isinstance(row, Mapping) else {"source_id": row}
            for row in omitted.get("omitted_sources") or []
        ]
        payload["rebound_packets"] = [
            dict(row) if isinstance(row, Mapping) else {"evidence_id": row}
            for row in omitted.get("rebound_packets") or []
        ]
        payload["downgraded_claims"] = [
            dict(row) if isinstance(row, Mapping) else {"claim_id": row}
            for row in omitted.get("downgraded_claims") or []
        ]
        return payload
    if isinstance(omitted, list):
        payload = _empty_omitted()
        payload["omitted_claims"] = [str(item) for item in omitted]
        return payload
    return _empty_omitted()


def _merge_omitted(
    first: Mapping[str, list[Any]],
    second: Mapping[str, list[Any]] | None,
) -> dict[str, list[Any]]:
    merged = _normalize_omitted(first)
    extra = _normalize_omitted(second or {})
    for key in merged:
        seen = {json_key(row) for row in merged[key]}
        for row in extra[key]:
            marker = json_key(row)
            if marker not in seen:
                merged[key].append(row)
                seen.add(marker)
    return merged


def json_key(row: Any) -> str:
    if isinstance(row, Mapping):
        return str(sorted(row.items()))
    return str(row)


def _error_dict(exc: BaseException) -> dict[str, str]:
    return {
        "type": type(exc).__name__,
        "code": str(getattr(exc, "code", type(exc).__name__)),
        "message": str(exc)[:800],
    }


def _derived_payload(origin: VerifiedReplayOrigin) -> dict[str, Any]:
    digest = origin.seal_sha256.strip().casefold()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError("recorded_seal_sha256 must be a 64-hex digest from outside the copy")
    if origin.origin_kind == "copy_local_manifest":
        raise ValueError("copy_local_manifest is not a verified recorded digest")
    return {
        "seal_sha256": digest,
        "origin_kind": origin.origin_kind,
        "engine": receipt_engine(capture_engine_identity()),
    }


def unbind_citation_mismatches(result: ControllerResult) -> list[str]:
    """Unbind packets whose citation sha no longer matches the surviving node."""

    sources = {
        str(row["source_id"]): row
        for row in result.sources
        if isinstance(row, dict) and row.get("source_id")
    }
    dropped: list[str] = []
    for packet in result.evidence:
        if not isinstance(packet, dict) or packet.get("source_id") is None:
            continue
        source = sources.get(str(packet["source_id"]))
        citation = packet.get("citation")
        if not isinstance(citation, dict):
            continue
        artifact = source.get("artifact_ref") if source else None
        cited = citation.get("artifact_sha256")
        actual = artifact.get("sha256") if isinstance(artifact, dict) else None
        if cited and cited != actual:
            claim_id = packet.get("claim_id")
            packet["source_id"] = None
            if isinstance(claim_id, str):
                dropped.append(claim_id)
    return dropped


def publish_controller_result(
    result: ControllerResult,
    *,
    artifact_root: Path,
    verify_artifacts: bool = True,
    origin: VerifiedReplayOrigin | None = None,
) -> PublicationResult:
    derived = _derived_payload(origin) if origin is not None else None
    try:
        contract = compile_shared_contract(
            result, artifact_root=artifact_root, verify_artifacts=verify_artifacts
        )
        document = contract.to_dict()
        return PublicationResult(
            contract_document=document,
            contract_kind="full",
            omitted=_empty_omitted(),
            derived_from_seal=derived,
            synthesis_claims=len((document.get("synthesis") or {}).get("claims") or []),
        )
    except Exception as exc:
        full_error = _error_dict(exc)
        if result.selection_mode != "CLIENT_SELECTED":
            return PublicationResult(
                contract_document=None,
                contract_kind=None,
                omitted=_empty_omitted(),
                full_compile_error=full_error,
                derived_from_seal=derived,
            )
        subset, omitted_raw = client_selected_representable_result(result)
        omitted = _normalize_omitted(omitted_raw)
        if subset is None:
            fallback = {
                "full_compile": {
                    "code": full_error["code"],
                    "message": full_error["message"],
                },
                "subset_compile": {
                    "code": "REPRESENTABLE_SUBSET_EMPTY",
                    "message": "representable subset was empty or not contract-ready",
                },
            }
            return PublicationResult(
                contract_document=None,
                contract_kind=None,
                omitted=omitted,
                full_compile_error=full_error,
                contract_fallback_error=fallback,
                derived_from_seal=derived,
            )
        try:
            contract = compile_shared_contract(
                subset, artifact_root=artifact_root, verify_artifacts=verify_artifacts
            )
            document = contract.to_dict()
            return PublicationResult(
                contract_document=document,
                contract_kind="subset",
                omitted=omitted,
                derived_from_seal=derived,
                synthesis_claims=len(
                    (document.get("synthesis") or {}).get("claims") or []
                ),
            )
        except Exception as subset_exc:
            extra = unbind_citation_mismatches(subset)
            if extra:
                tighter, extra_omitted = client_selected_representable_result(subset)
                omitted = _merge_omitted(omitted, extra_omitted)
                if tighter is not None:
                    try:
                        contract = compile_shared_contract(
                            tighter,
                            artifact_root=artifact_root,
                            verify_artifacts=verify_artifacts,
                        )
                        document = contract.to_dict()
                        return PublicationResult(
                            contract_document=document,
                            contract_kind="subset",
                            omitted=omitted,
                            derived_from_seal=derived,
                            synthesis_claims=len(
                                (document.get("synthesis") or {}).get("claims") or []
                            ),
                        )
                    except Exception as tighter_exc:
                        subset_exc = tighter_exc
            subset_error = _error_dict(subset_exc)
            fallback = {
                "full_compile": {
                    "code": full_error["code"],
                    "message": full_error["message"],
                },
                "subset_compile": {
                    "code": subset_error["code"],
                    "message": subset_error["message"],
                },
            }
            return PublicationResult(
                contract_document=None,
                contract_kind=None,
                omitted=omitted,
                full_compile_error=full_error,
                subset_compile_error=subset_error,
                contract_fallback_error=fallback,
                derived_from_seal=derived,
            )
