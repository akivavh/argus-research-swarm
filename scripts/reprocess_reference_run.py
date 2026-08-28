"""Offline replay of a sealed-run checkpoint through the controller.

No provider call is made. Pass --run-dir (the run folder with
runtime/checkpoint.v1.json), --raw-json (pre-namespace worker output),
and --attempt-id.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_swarm.contracts.compiler import compile_shared_contract  # noqa: E402
from research_swarm.controller import (  # noqa: E402
    ControllerError,
    ControllerResult,
    ResearchController,
)
from research_swarm.provider import (  # noqa: E402
    ProviderReceipt,
    ProviderResult,
    ScriptedProvider,
    WorkerOutput,
)
from research_swarm.retention import RetentionStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir",
        required=True,
        type=Path,
        help="sealed run directory containing runtime/checkpoint.v1.json",
    )
    parser.add_argument(
        "--raw-json",
        required=True,
        type=Path,
        help="pre-namespace worker output JSON",
    )
    parser.add_argument(
        "--attempt-id",
        required=True,
        help="attempt_id to roll back and replay",
    )
    args = parser.parse_args(argv)

    run_dir = args.run_dir.expanduser().resolve()
    checkpoint = json.loads((run_dir / "runtime" / "checkpoint.v1.json").read_text("utf-8"))
    result = ControllerResult.from_checkpoint(checkpoint["checkpoint"])

    print("=== reference run as recorded ===")
    print("state          :", result.state)
    print("error          :", json.dumps(result.error))
    print("claims merged  :", len(result.claims))
    print("sources        :", len(result.sources))
    print("failed_branches:", [row.get("code") for row in result.failed_branches])

    attempt = next(item for item in result.attempts if item.attempt_id == args.attempt_id)
    branch = next(item for item in result.branches if item.branch_id == attempt.branch_id)
    print("\ntarget branch  :", branch.branch_id)
    print("root_claim_id  :", branch.root_claim_id)

    before = len(result.claims)
    doomed = {
        claim["claim_id"]
        for claim in result.claims
        if claim.get("owner_branch_id") == branch.branch_id
    }
    result.claims[:] = [c for c in result.claims if c["claim_id"] not in doomed]
    result.evidence[:] = [e for e in result.evidence if e.get("claim_id") not in doomed]
    print(
        f"\nrolled back {before - len(result.claims)} partially merged claims "
        f"-> {len(result.claims)} claims stand"
    )

    raw = json.loads(args.raw_json.expanduser().resolve().read_text("utf-8"))
    output = WorkerOutput.from_mapping(raw)
    print("raw worker output validates against the worker schema:", True)
    print("raw claims     :", len(output.claims))

    receipt_row = next(
        row for row in result.provider_receipts if row.get("attempt_id") == args.attempt_id
    )
    receipt_fields = {
        key: (tuple(value) if key in {"tool_names", "tool_receipts"} else value)
        for key, value in receipt_row.items()
        if key != "schema_version"
    }
    receipt_fields.setdefault("prompt_bytes", 0)
    receipt = ProviderReceipt(**receipt_fields)
    provider_result = ProviderResult(output=output, receipt=receipt, artifacts=())

    controller = ResearchController(ScriptedProvider([]), RetentionStore(run_dir))
    controller._active_result = result

    namespaced, _ = controller._namespace_provider_result(
        result, branch, attempt, provider_result
    )

    root_id = str(branch.root_claim_id)
    aliased = [row for row in namespaced["claims"] if row["claim_id"] == root_id]
    print("\n=== namespacing decision ===")
    print("claims that inherited the root claim id:", len(aliased))
    for row in namespaced["claims"]:
        if row["claim_id"].endswith("no_x_trail") or "no_x_trail" in row["claim_id"]:
            print("  c10_no_x_trail ->", row["claim_id"])
            print("      parent    ->", row["parent_claim_id"])

    claim_index = {claim["claim_id"]: claim for claim in result.claims}
    source_index = {source["source_id"]: source for source in result.sources}
    retained_index = {
        artifact["source_id"]: artifact for artifact in result.retained_artifacts
    }

    print("\n=== merge ===")
    try:
        controller._merge_claims(
            tuple(namespaced["claims"]),
            branch,
            result,
            claim_index,
            source_index,
            retained_index,
        )
    except ControllerError as exc:
        print("MERGE FAILED:", exc.code, exc)
        return 1

    print("merge completed with no CLAIM_ID_COLLISION")
    print("claims after merge:", len(result.claims))

    controller._merge_gaps(
        tuple(namespaced["gaps"]),
        branch,
        attempt,
        result,
        claim_index,
        source_index,
    )
    print("followups after gap merge:", len(result.followups))
    root = next(c for c in result.claims if c["claim_id"] == root_id)
    print("\nroot claim keeps its own text:")
    print("  ", root["text"][:150])

    print("\n=== contract ===")
    result.state = "COMPLETED"
    result.error = None
    try:
        contract = compile_shared_contract(result, artifact_root=run_dir)
        print("contract emitted:", contract.document["schema_version"])
        print("synthesis claims:", len(contract.document["synthesis"]["claims"]))
    except Exception as exc:  # noqa: BLE001
        print("contract NOT emitted:", type(exc).__name__, str(exc)[:400])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
