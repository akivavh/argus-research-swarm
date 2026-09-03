"""Offline replay of a sealed-run checkpoint through the controller.

No provider call is made.

Seal-time recovery (issue packet / TROUBLESHOOTING):

    python scripts/reprocess_reference_run.py --run <path-to-run-dir>

Single-attempt claim-merge replay:

    python scripts/reprocess_reference_run.py --run-dir <path> --raw-json <worker.json> --attempt-id <id>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_swarm.contracts.compiler import (  # noqa: E402
    client_selected_representable_result,
    compile_shared_contract,
)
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


def reprocess_failed_run(run_dir: Path) -> int:
    """Re-seal a checkpoint under current coverage-merge rules. No provider."""

    checkpoint_path = run_dir / "runtime" / "checkpoint.v1.json"
    wrapper = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    inner = wrapper["checkpoint"] if "checkpoint" in wrapper else wrapper
    result = ControllerResult.from_checkpoint(inner)

    print("=== recorded checkpoint ===")
    print("run_id         :", result.run_id)
    print("state          :", result.state)
    print("error          :", json.dumps(result.error))
    print("claims         :", len(result.claims))
    print("sources        :", len(result.sources))
    print("coverage rows  :", len(result.coverage))
    print("failed_branches:", [row.get("code") for row in result.failed_branches])

    recorded_error = result.error
    try:
        ResearchController._finalize_coverage(result)
        ResearchController._finalize_branch_genealogy(result)
        ResearchController._aggregate_telemetry(result)
    except ControllerError as exc:
        print("\n=== finalize still failed ===")
        print("code   :", exc.code)
        print("detail :", str(exc))
        return 1

    result.state = "COMPLETED"
    result.error = None
    if recorded_error and recorded_error.get("code") == "COVERAGE_ITEM_DUPLICATE":
        result.stop_reason = (
            "Reprocessed under current coverage-merge rules; no provider calls."
        )
    manifest = result.coverage_manifest
    print("\n=== after current _finalize_coverage ===")
    print("state          :", result.state)
    print("coverage rows  :", len(result.coverage))
    print("merged_rows    :", manifest.get("merged_rows"))
    print("item_count     :", manifest.get("item_count"))
    print("counts         :", json.dumps(manifest.get("counts")))

    print("\n=== contract ===")
    contract_document = None
    try:
        contract = compile_shared_contract(result, artifact_root=run_dir)
        contract_document = contract.document
        print("contract emitted:", contract_document["schema_version"])
        print("synthesis claims:", len(contract_document["synthesis"]["claims"]))
    except Exception as exc:  # noqa: BLE001
        if result.selection_mode == "CLIENT_SELECTED":
            subset, omitted = client_selected_representable_result(result)
            print("full compile failed:", type(exc).__name__, str(exc)[:300])
            print("omitted from subset:", omitted)
            if subset is not None:
                try:
                    contract = compile_shared_contract(subset, artifact_root=run_dir)
                    contract_document = contract.document
                    print("subset contract emitted:", contract_document["schema_version"])
                    print(
                        "subset synthesis claims:",
                        len(contract_document["synthesis"]["claims"]),
                    )
                except Exception as subset_exc:  # noqa: BLE001
                    print(
                        "subset contract NOT emitted:",
                        type(subset_exc).__name__,
                        str(subset_exc)[:400],
                    )
        else:
            print("contract NOT emitted:", type(exc).__name__, str(exc)[:400])
            return 1

    print("\n=== recovered ledger ===")
    print("state   :", result.state)
    print("claims  :", len(result.claims))
    print("sources :", len(result.sources))
    print("contract:", "emitted" if contract_document is not None else "not emitted")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        type=Path,
        help="run directory to re-seal from checkpoint (no provider calls)",
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        help="sealed run directory containing runtime/checkpoint.v1.json",
    )
    parser.add_argument(
        "--raw-json",
        type=Path,
        help="pre-namespace worker output JSON",
    )
    parser.add_argument(
        "--attempt-id",
        help="attempt_id to roll back and replay",
    )
    args = parser.parse_args(argv)

    if args.run is not None:
        return reprocess_failed_run(args.run.expanduser().resolve())
    if args.run_dir is None or args.raw_json is None or args.attempt_id is None:
        parser.error(
            "pass --run <path> to re-seal a failed run, or "
            "--run-dir, --raw-json and --attempt-id for single-attempt replay"
        )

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
