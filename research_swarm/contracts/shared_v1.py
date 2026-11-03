"""Typed facade over SharedResearchContract, including native TEAM v1.3.0."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from scripts import shared_research_contract as _frozen


CONTRACT_VERSION = _frozen.CONTRACT_VERSION
CONTRACT_V1_3_0 = _frozen.CONTRACT_V1_3_0
ContractValidationError = _frozen.ContractValidationError
canonical_json_bytes = _frozen.canonical_json_bytes
canonical_sha256 = _frozen.canonical_sha256
ledger_event_hash = _frozen.ledger_event_hash
rehash_ledger = _frozen.rehash_ledger
schema_path_for_version = _frozen.schema_path_for_version


@dataclass(frozen=True)
class SharedResearchContract:
    """Immutable-by-convention validated contract value."""

    document: dict[str, Any]
    receipt: dict[str, Any]

    @classmethod
    def validate(
        cls,
        document: Mapping[str, Any],
        *,
        artifact_root: Path,
        verify_artifacts: bool = True,
    ) -> "SharedResearchContract":
        candidate = deepcopy(dict(document))
        receipt = _frozen.validate_contract(
            candidate,
            artifact_root=artifact_root,
            verify_artifacts=verify_artifacts,
        )
        return cls(candidate, receipt)

    @property
    def sha256(self) -> str:
        return canonical_sha256(self.document)

    def to_dict(self) -> dict[str, Any]:
        return deepcopy(self.document)


def validate_shared_contract(
    document: Mapping[str, Any],
    *,
    artifact_root: Path,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    return SharedResearchContract.validate(
        document,
        artifact_root=artifact_root,
        verify_artifacts=verify_artifacts,
    ).receipt


def run_lane_v2_adapter(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Cross the existing pinned P8 lane boundary without mutating input."""

    return _frozen.run_adapter(
        "p8-1-lane-response.v2",
        CONTRACT_VERSION,
        deepcopy(dict(payload)),
    )

