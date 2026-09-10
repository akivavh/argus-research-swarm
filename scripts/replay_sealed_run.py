"""Replay a sealed CLIENT_SELECTED run through current merge and compile.

``scripts/reprocess_reference_run.py --run`` does not re-merge when the
sealed checkpoint has empty ``staged_results``. This script restages
``attempt_outputs`` onto the pre-merge ledger (seeds from ``request.v1.json``,
not the sealed source set) and runs ``_merge_staged_results`` with a shared
source_index, then compiles the frozen contract (full, or the representable
subset). No provider call.

    python scripts/replay_sealed_run.py --run <path-to-copied-run-dir>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_swarm.contracts.compiler import (  # noqa: E402
    _rewrite_packet_source_ids,
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.policy import canonical_url, is_social_url  # noqa: E402
from research_swarm.controller import (  # noqa: E402
    ControllerResult,
    ResearchController,
    _safe_id,
)
from research_swarm.provider import ScriptedProvider  # noqa: E402
from research_swarm.retention import RetentionStore  # noqa: E402

PROVIDER_FAIL_CODES = frozenset(
    {
        "INITIAL_PHASE_EMPTY",
        "TRACE_TOOL_RECEIPT_ORPHAN",
        "WORKER_OUTPUT_MISSING",
        "WORKER_CANCELLED",
    }
)
MEMBER_BRANCH_RE = re.compile(r"^branch:roster:(m\d+)$")


def load_checkpoint_payload(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "runtime" / "checkpoint.v1.json"
    wrapper = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(wrapper, dict) and isinstance(wrapper.get("checkpoint"), dict):
        return wrapper["checkpoint"]
    if not isinstance(wrapper, dict):
        raise ValueError(f"checkpoint is not an object: {path}")
    return wrapper


def load_request(run_dir: Path, result: ControllerResult) -> dict[str, Any]:
    path = run_dir / "request.v1.json"
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return payload
    return dict(result.request)


def _seed_rows(request: dict[str, Any], *, observed_at: str, branch_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, url in enumerate(request.get("seed_urls") or []):
        source_id = _safe_id("source", f"seed:{index + 1}")
        canonical = canonical_url(url)
        social = is_social_url(url)
        rows.append(
            {
                "source_id": source_id,
                "parent_source_id": None,
                "discovered_via": None,
                "kind": "signal" if social else "lead",
                "url": canonical,
                "title": "Owner-provided seed",
                "publisher": "",
                "authority": "social_self_report" if social else "none",
                "scope": "about_the_post" if social else "about_source_content",
                "observed_at": observed_at,
                "access_state": "observed",
                "artifact_ref": None,
                "exact_gap": (
                    "Seed must be retrieved and retained before it can support a disposition."
                ),
                "branch_id": branch_id,
                "origin_event_id": None,
                "declared_audit_source": True,
                "declaration_kind": "seed_url",
            }
        )
    return rows


def rebuild_premerge_ledger(result: ControllerResult, request: dict[str, Any]) -> dict[str, Any]:
    """Replace the sealed merge with the pre-merge seed + local-source ledger."""

    local_rows = [
        deepcopy(row)
        for row in result.sources
        if isinstance(row, dict) and row.get("declaration_kind") == "local_source"
    ]
    prior_rows = [
        deepcopy(row)
        for row in result.sources
        if isinstance(row, dict) and row.get("declaration_kind") == "prior_source"
    ]
    root_id = next(
        (
            branch.branch_id
            for branch in result.branches
            if branch.parent_branch_id is None
        ),
        "branch:roster-root",
    )
    observed_at = str(result.created_at)
    seeds = _seed_rows(request, observed_at=observed_at, branch_id=root_id)
    seed_ids = tuple(row["source_id"] for row in seeds)
    local_ids = tuple(str(row["source_id"]) for row in local_rows)
    prior_ids = tuple(str(row["source_id"]) for row in prior_rows)
    declared = seed_ids + local_ids + prior_ids

    result.request = deepcopy(request)
    result.sources = seeds + local_rows + prior_rows
    result.claims = []
    result.evidence = []
    result.followups = []
    result.coverage = []
    result.source_aliases = {}
    result.summaries = []
    result.ledger_revisions = []
    result.absence_ledger = []
    result.search_breadth_challenges = []
    result.staged_results = {}
    result.coverage_manifest = {}
    result.branch_genealogy = []
    result.pending_input_requests = []
    result.failed_branches = [
        deepcopy(row)
        for row in result.failed_branches
        if str(row.get("code") or "") in PROVIDER_FAIL_CODES
    ]
    for branch in result.branches:
        branch.source_ids = declared
    return {
        "seed_count": len(seeds),
        "local_count": len(local_rows),
        "prior_count": len(prior_rows),
        "provider_failed_branches": len(result.failed_branches),
    }


def restage_attempt_outputs(result: ControllerResult) -> int:
    """Put COMPLETED attempt_outputs back into staged_results."""

    staged = 0
    for attempt in result.attempts:
        if attempt.status != "COMPLETED":
            continue
        output = result.attempt_outputs.get(attempt.attempt_id)
        if not isinstance(output, dict):
            continue
        result.staged_results[attempt.attempt_id] = {
            "branch_id": attempt.branch_id,
            "output": deepcopy(output),
        }
        staged += 1
    return staged


def _recompute_error(result: ControllerResult) -> None:
    remaining = list(result.failed_branches)
    engine = [
        row
        for row in remaining
        if str(row.get("code") or "") not in PROVIDER_FAIL_CODES
    ]
    if engine:
        first = engine[0]
        result.error = {
            "code": "PARTIAL_MEMBER_FAILURE",
            "message": str(first.get("message") or first.get("code") or ""),
        }
        return
    if remaining:
        first = remaining[0]
        result.error = {
            "code": "PARTIAL_PROVIDER_FAILURE",
            "message": str(first.get("message") or first.get("code") or ""),
        }
        return
    result.error = None


def sync_evidence_to_sources(result: ControllerResult) -> int:
    """Stamp packets onto the surviving source after alias rewrite.

    The compiler rewrites ``packet.source_id`` through ``source_aliases``
    onto a registered node and then requires ``packet.scope == source.scope``.
    Merge-time packets still name the worker id, so a later content-dedupe
    leaves a stale scope on the frozen packet.
    """

    sources = {
        str(row["source_id"]): row
        for row in result.sources
        if isinstance(row, dict) and row.get("source_id")
    }
    registered = set(sources)
    fixed = 0
    for packet in result.evidence:
        if not isinstance(packet, dict):
            continue
        before = packet.get("source_id")
        _rewrite_packet_source_ids(
            packet, registered, result.source_aliases, result.sources
        )
        source = sources.get(str(packet.get("source_id") or ""))
        if source is None:
            continue
        changed = packet.get("source_id") != before
        if packet.get("scope") != source.get("scope"):
            packet["scope"] = source.get("scope")
            changed = True
        if packet.get("authority") != source.get("authority"):
            packet["authority"] = source.get("authority")
            changed = True
        retrieved = source.get("access_state") == "retrieved"
        if packet.get("retrieved") != retrieved:
            packet["retrieved"] = retrieved
            changed = True
        if changed:
            fixed += 1
    return fixed


def merge_restaged(
    result: ControllerResult,
    run_dir: Path,
    *,
    verify_artifacts: bool = True,
) -> None:
    retention = RetentionStore(run_dir) if verify_artifacts else None
    controller = ResearchController(
        ScriptedProvider([]),
        retention,
        checkpoint_sink=lambda _cp: None,
    )
    controller._active_result = result
    branch_index = {branch.branch_id: branch for branch in result.branches}
    source_index = {row["source_id"]: row for row in result.sources}
    claim_index: dict[str, dict[str, Any]] = {}
    retained_index = {
        row["source_id"]: row for row in result.retained_artifacts if row.get("source_id")
    }
    controller._merge_staged_results(
        result, branch_index, source_index, claim_index, retained_index
    )
    sync_evidence_to_sources(result)
    controller._stop_client_selected_root(result)
    result.state = "COMPLETED"
    ResearchController._prepare_lineage(result)
    result.stop_reason = ResearchController._derive_stop_reason(result)
    ResearchController._finalize_coverage(result)
    ResearchController._finalize_branch_genealogy(result)
    ResearchController._aggregate_telemetry(result)
    _recompute_error(result)


def mark_unfrozen_packets(result: ControllerResult) -> list[str]:
    """Unbind packets the frozen contract still cannot stamp after alias rewrite.

    Citation hashes and adopt-on-non-material are properties of the surviving
    node, not of the worker id. The official representable subset does not
    drop them; this pass marks those packets unbound so the same subset
    machinery omits the claim.
    """

    sources = {
        str(row["source_id"]): row
        for row in result.sources
        if isinstance(row, dict) and row.get("source_id")
    }
    packets_by_id = {
        str(packet["evidence_id"]): packet
        for packet in result.evidence
        if isinstance(packet, dict) and packet.get("evidence_id")
    }
    dropped: list[str] = []

    def _unbind(packet: dict[str, Any]) -> None:
        claim_id = packet.get("claim_id")
        packet["source_id"] = None
        if isinstance(claim_id, str):
            dropped.append(claim_id)

    for packet in result.evidence:
        if not isinstance(packet, dict) or packet.get("source_id") is None:
            continue
        source = sources.get(str(packet["source_id"]))
        citation = packet.get("citation")
        if isinstance(citation, dict):
            artifact = source.get("artifact_ref") if source else None
            cited = citation.get("artifact_sha256")
            actual = artifact.get("sha256") if isinstance(artifact, dict) else None
            if cited and cited != actual:
                _unbind(packet)
                continue
        if (
            source is not None
            and packet.get("disposition") == "adopt"
            and source.get("kind") not in {"material", "corroborating"}
        ):
            _unbind(packet)

    latest: dict[str, dict[str, Any]] = {}
    for event in result.ledger_revisions:
        if isinstance(event, dict) and isinstance(event.get("claim_id"), str):
            latest[str(event["claim_id"])] = event
    for event in latest.values():
        if event.get("disposition") != "adopt":
            continue
        for evidence_id in event.get("evidence_ids") or []:
            packet = packets_by_id.get(str(evidence_id))
            if not isinstance(packet, dict) or packet.get("source_id") is None:
                continue
            source = sources.get(str(packet["source_id"]))
            if source is not None and source.get("kind") not in {
                "material",
                "corroborating",
            }:
                _unbind(packet)
    return dropped


def _omission_record(omitted: Any) -> dict[str, list[Any]]:
    if isinstance(omitted, Mapping) and "omitted_claims" in omitted:
        packets = [
            dict(row) if isinstance(row, Mapping) else {"evidence_id": row}
            for row in omitted.get("omitted_packets") or []
        ]
        rebound = [
            dict(row) if isinstance(row, Mapping) else {"evidence_id": row}
            for row in omitted.get("rebound_packets") or []
        ]
        sources = [
            dict(row) if isinstance(row, Mapping) else {"source_id": row}
            for row in omitted.get("omitted_sources") or []
        ]
        return {
            "omitted_claims": [str(item) for item in omitted.get("omitted_claims") or []],
            "omitted_packets": packets,
            "omitted_sources": sources,
            "rebound_packets": rebound,
        }
    if isinstance(omitted, list):
        return {
            "omitted_claims": [str(item) for item in omitted],
            "omitted_packets": [],
            "omitted_sources": [],
            "rebound_packets": [],
        }
    return {
        "omitted_claims": [],
        "omitted_packets": [],
        "omitted_sources": [],
        "rebound_packets": [],
    }


def _merge_omissions(*records: Any) -> dict[str, list[Any]]:
    claims: list[str] = []
    packets: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    rebound: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    seen_packets: set[str] = set()
    seen_sources: set[str] = set()
    seen_rebound: set[str] = set()
    for record in records:
        if isinstance(record, list) and record and not isinstance(record[0], Mapping):
            normalized = {
                "omitted_claims": record,
                "omitted_packets": [],
                "omitted_sources": [],
                "rebound_packets": [],
            }
        else:
            normalized = _omission_record(record)
        for claim_id in normalized["omitted_claims"]:
            if claim_id not in seen_claims:
                seen_claims.add(claim_id)
                claims.append(claim_id)
        for packet in normalized["omitted_packets"]:
            key = str(packet.get("evidence_id") or packet.get("followup_id") or packet)
            if key not in seen_packets:
                seen_packets.add(key)
                packets.append(packet)
        for source in normalized.get("omitted_sources") or []:
            key = str(source.get("source_id") or source)
            if key not in seen_sources:
                seen_sources.add(key)
                sources.append(source)
        for packet in normalized.get("rebound_packets") or []:
            key = str(packet.get("evidence_id") or packet)
            if key not in seen_rebound:
                seen_rebound.add(key)
                rebound.append(packet)
    return {
        "omitted_claims": claims,
        "omitted_packets": packets,
        "omitted_sources": sources,
        "rebound_packets": rebound,
    }


def compile_replayed(
    result: ControllerResult,
    run_dir: Path,
    *,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "contract_emitted": False,
        "contract_kind": None,
        "schema_version": None,
        "synthesis_claims": 0,
        "full_compile_error": None,
        "subset_omitted": {
            "omitted_claims": [],
            "omitted_packets": [],
            "omitted_sources": [],
            "rebound_packets": [],
        },
        "subset_compile_error": None,
        "document": None,
    }
    try:
        contract = compile_shared_contract(
            result, artifact_root=run_dir, verify_artifacts=verify_artifacts
        )
        document = contract.document
        report.update(
            {
                "contract_emitted": True,
                "contract_kind": "full",
                "schema_version": document.get("schema_version"),
                "synthesis_claims": len((document.get("synthesis") or {}).get("claims") or []),
                "document": document,
            }
        )
        return report
    except Exception as exc:  # noqa: BLE001
        report["full_compile_error"] = {
            "type": type(exc).__name__,
            "code": str(getattr(exc, "code", type(exc).__name__)),
            "message": str(exc)[:800],
        }
        if result.selection_mode != "CLIENT_SELECTED":
            return report
        subset, omitted = client_selected_representable_result(result)
        report["subset_omitted"] = _omission_record(omitted)
        if subset is None:
            return report
        try:
            contract = compile_shared_contract(
                subset, artifact_root=run_dir, verify_artifacts=verify_artifacts
            )
            document = contract.document
            report.update(
                {
                    "contract_emitted": True,
                    "contract_kind": "subset",
                    "schema_version": document.get("schema_version"),
                    "synthesis_claims": len(
                        (document.get("synthesis") or {}).get("claims") or []
                    ),
                    "document": document,
                }
            )
        except Exception as subset_exc:  # noqa: BLE001
            extra = mark_unfrozen_packets(subset)
            if extra:
                tighter, extra_omitted = client_selected_representable_result(subset)
                report["subset_omitted"] = _merge_omissions(
                    omitted, extra_omitted, extra
                )
                if tighter is not None:
                    try:
                        contract = compile_shared_contract(
                            tighter,
                            artifact_root=run_dir,
                            verify_artifacts=verify_artifacts,
                        )
                        document = contract.document
                        report.update(
                            {
                                "contract_emitted": True,
                                "contract_kind": "subset",
                                "schema_version": document.get("schema_version"),
                                "synthesis_claims": len(
                                    (document.get("synthesis") or {}).get("claims") or []
                                ),
                                "document": document,
                                "subset_compile_error": None,
                            }
                        )
                        return report
                    except Exception as tighter_exc:  # noqa: BLE001
                        subset_exc = tighter_exc
            report["subset_compile_error"] = {
                "type": type(subset_exc).__name__,
                "code": str(getattr(subset_exc, "code", type(subset_exc).__name__)),
                "message": str(subset_exc)[:800],
            }
        return report


def _canon_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _is_http(url: Any) -> bool:
    return isinstance(url, str) and (
        url.startswith("http://") or url.startswith("https://")
    )


def _source_http_url(src: dict[str, Any]) -> str | None:
    if _is_http(src.get("url")):
        return _canon_url(str(src["url"]))
    for item in src.get("observed_urls") or []:
        if _is_http(item):
            return _canon_url(str(item))
    return None


def measure_sources_and_claims(
    result: ControllerResult,
    *,
    synthesis_claims: int,
) -> dict[str, Any]:
    unique: set[str] = set()
    url_branches: dict[str, set[str]] = defaultdict(set)
    for src in result.sources:
        if not isinstance(src, dict):
            continue
        url = _source_http_url(src)
        if not url:
            continue
        unique.add(url)
        match = MEMBER_BRANCH_RE.match(str(src.get("branch_id") or ""))
        if match:
            url_branches[url].add(match.group(1))
    exclusive = {url for url, members in url_branches.items() if len(members) == 1}
    failed = Counter(str(row.get("code") or "") for row in result.failed_branches)
    origin = {}
    manifest = result.coverage_manifest if isinstance(result.coverage_manifest, dict) else {}
    raw_origin = manifest.get("sources_by_origin")
    if isinstance(raw_origin, dict):
        origin = {
            key: deepcopy(value)
            for key, value in raw_origin.items()
            if key in {"x", "web", "local", "tool_calls", "claims_basis"}
        }
    classes = Counter(
        str(row.get("verification_class") or "")
        for row in result.claims
        if isinstance(row, dict) and row.get("verification_class")
    )
    discovered = sum(
        1
        for row in result.sources
        if isinstance(row, dict)
        and row.get("discovered_via")
        and row.get("discovered_via") != row.get("source_id")
    )
    return {
        "n_web_unique": len(unique),
        "n_web_exclusive": len(exclusive),
        "unique_urls": sorted(unique),
        "exclusive_urls": sorted(exclusive),
        "n_claims_emitted": len(result.claims),
        "n_synthesis_claims": synthesis_claims,
        "n_sources": len(result.sources),
        "n_evidence": len(result.evidence),
        "n_followups": len(result.followups),
        "failed_branches": dict(failed),
        "self_parents": sum(
            1
            for row in result.sources
            if isinstance(row, dict) and row.get("parent_source_id") == row.get("source_id")
        ),
        "sources_by_origin": origin,
        "verification_class": {
            "only_x": int(classes.get("only_x") or 0),
            "x_verified_web": int(classes.get("x_verified_web") or 0),
            "only_web": int(classes.get("only_web") or 0),
        },
        "n_discovered_via": discovered,
    }


def replay_sealed_run(
    run_dir: Path,
    *,
    out_dir: Path | None = None,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    run_dir = run_dir.expanduser().resolve()
    payload = load_checkpoint_payload(run_dir)
    result = ControllerResult.from_sealed_payload(payload)
    request = load_request(run_dir, result)
    premerge = rebuild_premerge_ledger(result, request)
    staged = restage_attempt_outputs(result)
    merge_restaged(result, run_dir, verify_artifacts=verify_artifacts)
    compiled = compile_replayed(
        result, run_dir, verify_artifacts=verify_artifacts
    )
    metrics = measure_sources_and_claims(
        result, synthesis_claims=int(compiled["synthesis_claims"])
    )
    document = compiled.pop("document")
    report = {
        "run_id": result.run_id,
        "state": result.state,
        "error": deepcopy(result.error),
        "selection_mode": result.selection_mode,
        "premerge": premerge,
        "staged_attempts": staged,
        "contract_emitted": compiled["contract_emitted"],
        "contract_kind": compiled["contract_kind"],
        "schema_version": compiled["schema_version"],
        "full_compile_error": compiled["full_compile_error"],
        "subset_omitted": compiled["subset_omitted"],
        "subset_compile_error": compiled["subset_compile_error"],
        **metrics,
    }
    dest = (out_dir or (run_dir / "replay")).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "controller-result.v1.json").write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if document is not None:
        (dest / "shared-research-contract.v1.json").write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    serialisable = {
        key: value
        for key, value in report.items()
        if key not in {"unique_urls", "exclusive_urls"}
    }
    serialisable["unique_urls"] = report["unique_urls"]
    serialisable["exclusive_urls"] = report["exclusive_urls"]
    (dest / "metrics.json").write_text(
        json.dumps(serialisable, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    report["out_dir"] = str(dest)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        type=Path,
        required=True,
        help="copied sealed run directory (runtime/checkpoint.v1.json)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="directory for replay artefacts (default: <run>/replay)",
    )
    parser.add_argument(
        "--no-verify-artifacts",
        action="store_true",
        help="skip retained-artifact byte checks (tests only)",
    )
    args = parser.parse_args(argv)
    report = replay_sealed_run(
        args.run,
        out_dir=args.out,
        verify_artifacts=not args.no_verify_artifacts,
    )
    printable = {
        key: value
        for key, value in report.items()
        if key not in {"unique_urls", "exclusive_urls"}
    }
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if report["contract_emitted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
