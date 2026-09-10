"""Issue #123: native publication does not synthesize a P8 lane-adapter round trip.

Legacy adapters stay at real import/export boundaries. The dynamic compiler
emits one registered native-compiler audit record instead of rebuilding a
P8 payload, running the adapter, and keeping only the audit field.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.contracts.shared_v1 import CONTRACT_VERSION
from tests.test_issue_123_routing_explanations import _two_member_clean_result

COMPILER_PATH = (
    Path(__file__).resolve().parents[1] / "research_swarm" / "contracts" / "compiler.py"
)
NATIVE_SOURCE = "dynamic-controller-result.v1"
NATIVE_TRANSFORM = "dynamic-compiler-v1"


def test_compiler_source_does_not_invoke_p8_lane_adapter() -> None:
    text = COMPILER_PATH.read_text(encoding="utf-8")
    assert "run_lane_v2_adapter" not in text
    assert "LANE_ADAPTER_ATTEMPT_EMPTY" not in text
    assert "_lane_adapter_audits" not in text


def test_native_compile_emits_one_registered_native_adapter_audit(
    tmp_path: Path,
) -> None:
    result = _two_member_clean_result(tmp_path, suffix="issue123-native-adapter")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    adapters = contract.document["audit"]["adapters"]
    assert len(adapters) == 1
    row = adapters[0]
    assert row["source_schema"] == NATIVE_SOURCE
    assert row["target_schema"] == CONTRACT_VERSION
    assert row["transform_version"] == NATIVE_TRANSFORM
    assert "p8-1-lane-response.v2" not in row["source_schema"]
    warnings = contract.document["audit"]["warnings"]
    assert all("reuses the pinned P8 lane adapter audit" not in item for item in warnings)


def test_troubleshooting_documents_native_adapter_audit() -> None:
    guide = (
        Path(__file__).resolve().parents[1] / "docs" / "TROUBLESHOOTING.md"
    ).read_text(encoding="utf-8")
    section = guide.split("### audit.adapters on native publication", 1)[1].split(
        "\n### ", 1
    )[0]
    collapsed = " ".join(section.split())
    assert "dynamic-compiler-v1" in collapsed
    assert "run_lane_v2_adapter" in collapsed
    assert "does not rebuild a P8 lane payload" in collapsed
