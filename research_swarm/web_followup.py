"""Finite host target manifest and evidence-derived outcomes; no dispatch loop."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from collections.abc import Mapping
from typing import Any

from .source_origin import claim_evidence_profile, verification_class_from_profile, origin_for_source

BRANCH_PREFIX = "branch:web-followup:"


def phase_purpose(branch_id: str) -> str:
    if branch_id.startswith(BRANCH_PREFIX):
        return "web_followup"
    if branch_id.startswith("branch:verification:"):
        return "adversarial"
    if branch_id == "branch:batches-synthesis":
        return "synthesis"
    return "discovery"


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _terminal_before_prompt(attempt: Any) -> bool:
    """Use the existing native negative proof, never a READY snapshot alone."""
    from .grok_isolation import PAPER_SEARCH_MCP_SERVER_NAME
    from .mcp_readiness import MCP_PREPROMPT_CODES, validate_mcp_readiness
    outcome = attempt.outcome or {}
    code = outcome.get("code")
    if code not in MCP_PREPROMPT_CODES:
        return False
    details = outcome.get("details") or {}
    receipt_report = (attempt.receipt or {}).get("mcp_readiness")
    report = details.get("mcp_readiness") or receipt_report
    if receipt_report and report != receipt_report:
        return False
    return validate_mcp_readiness([{"type": "error", "message": code, "mcpReadiness": report}],
        session_id=attempt.session_id, expected_servers=(PAPER_SEARCH_MCP_SERVER_NAME,), require_error=True) is not None


def freeze_manifest(result: Any) -> dict[str, Any]:
    plan = result.telemetry.get("search_plan") or {}
    resolved = plan.get("resolved") or {}
    targets, excluded = {}, []
    for claim in sorted(result.claims, key=lambda c: (
            str((result.roster_bindings.get(c.get("owner_branch_id")) or {}).get("member_id") or ""),
            str(c.get("proposition_id") or ""), c["claim_id"])):
        cid = claim["claim_id"]
        profile = claim_evidence_profile(cid, evidence=result.evidence, sources=result.sources)
        if verification_class_from_profile(profile) != "only_x":
            continue
        owner = str(claim.get("owner_branch_id") or "branch:principal")
        member = str((result.roster_bindings.get(owner) or {}).get("member_id") or "principal")
        member_plan = resolved.get(member) or {}
        reason = None
        if member_plan.get("effective") not in {"x_first", "parallel"}:
            reason = member_plan.get("reason") or "not_x_led"
        elif "WebFetch" not in member_plan.get("allowed_native_tools", []):
            reason = "webfetch_not_permitted"
        latest = next((r for r in reversed(result.ledger_revisions) if r.get("claim_id") == cid), {})
        if latest.get("disposition") == "reject" and "web" in profile.contradicting_packet_origins:
            reason = "already_refuted_web"
        if reason:
            excluded.append({"claim_id": cid, "member_id": member, "reason": reason})
            continue
        packets = [p for p in result.evidence if p.get("claim_id") == cid]
        followup = next((f for f in result.followups if f.get("claim_id") == cid), {})
        targets[cid] = {"claim_id": cid, "claim_instance_ids": [cid], "text": claim["text"],
            "text_sha256": text_sha256(claim["text"]), "proposition_id": claim.get("proposition_id"),
            "original_proposition_id": claim.get("proposition_id"),
            "owner_branch_id": owner, "member_id": member, "followup_id": followup.get("followup_id"),
            "original_evidence_ids": [p["evidence_id"] for p in packets],
            "source_ids": sorted({p["source_id"] for p in packets if p.get("source_id")}),
            "before_class": "only_x", "outcome": "pending", "attempt_ids": [], "new_evidence_ids": []}
    immutable = {"plan_sha256": plan.get("plan_sha256"), "roster_sha256": result.roster_sha256,
                 "targets": deepcopy(targets), "excluded": deepcopy(excluded)}
    classes = [verification_class_from_profile(claim_evidence_profile(c["claim_id"],
               evidence=result.evidence, sources=result.sources)) or "unclassified" for c in result.claims]
    return {"schema_version": "web-followup.v1", "planned": True,
            "plan_sha256": plan.get("plan_sha256"), "roster_sha256": result.roster_sha256,
            "manifest": immutable, "targets": targets, "excluded": excluded,
            "excluded_members": [{"member_id": mid, "requested": row.get("requested"),
                "effective": row.get("effective"), "reason": row.get("reason") or "not_x_led"}
                for mid, row in sorted(resolved.items()) if row.get("effective") not in {"x_first", "parallel"}],
            "before_followup": {"claims_basis": "ledger", "claim_count": len(result.claims),
                "claim_classes": {name: classes.count(name) for name in sorted(set(classes))}},
            "manifest_sha256": digest(immutable), "branches": {},
            "coverage": "partial" if targets else "not_applicable"}


def update_outcomes(result: Any) -> None:
    block = result.telemetry.get("web_followup")
    if not isinstance(block, dict):
        return
    branches = {b.branch_id: b for b in result.branches}
    for branch_id, batch in block["branches"].items():
        attempts = [a for a in result.attempts if a.branch_id == branch_id]
        branch = branches[branch_id]
        for cid in batch["claim_ids"]:
            row = block["targets"][cid]
            row["chunk_branch_id"] = branch_id
            row["chunk_index"] = batch["chunk_index"]
            row["attempt_ids"] = [a.attempt_id for a in attempts]
            new_packets = [p for p in result.evidence if p.get("claim_id") == cid
                           and p["evidence_id"] not in row["original_evidence_ids"]]
            row["new_evidence_ids"] = [p["evidence_id"] for p in new_packets]
            profile = claim_evidence_profile(cid, evidence=new_packets, sources=result.sources)
            support = "web" in profile.supporting_packet_origins
            refute = "web" in profile.contradicting_packet_origins
            retained = claim_evidence_profile(cid, evidence=result.evidence, sources=result.sources)
            conflict = ((support or refute) and "web" in retained.supporting_packet_origins
                        and "web" in retained.contradicting_packet_origins)
            outputs = [result.attempt_outputs.get(a.attempt_id) or {} for a in attempts]
            addressed = any(c.get("claim_id") == cid or c.get("parent_claim_id") == cid
                            for out in outputs for c in out.get("claims", [])) or any(
                g.get("claim_id") == cid for out in outputs for g in out.get("gaps", []))
            source_ids = {p.get("source_id") for p in new_packets}
            source_ids.update(sid for out in outputs for g in out.get("gaps", [])
                              if g.get("claim_id") == cid for sid in g.get("source_ids", []))
            access_failures = [{"source_id": s["source_id"], "state": s["access_state"]}
                for s in result.sources if s["source_id"] in source_ids
                and s.get("access_state") in {"inaccessible", "failed"}]
            access_failures.extend({"source_id": c["origin_source_id"], "state": c["state"],
                "reason": c.get("reason")} for out in outputs for c in out.get("coverage", [])
                if c.get("origin_source_id") in source_ids and c.get("state") in {"inaccessible", "failed"})
            if conflict:
                outcome = "conflicting"
            elif support:
                outcome = "supported_web"
            elif refute:
                outcome = "refuted_web"
            elif branch.status == "MERGED" and access_failures:
                outcome = "access_failed"
                row["access_failures"] = access_failures
            elif branch.status == "MERGED":
                outcome = "no_qualifying_web" if addressed else "target_omitted"
            elif branch.status in {"BLOCKED", "STOPPED"} or (
                    result.state in {"BLOCKED", "FAILED"} and result.error):
                code = str((attempts[-1].outcome or {}).get("code") or branch.stop_reason) if attempts else str(branch.stop_reason)
                if result.state == "CANCELLED":
                    code = "RUN_CANCELLED"
                elif code == "None" and result.error:
                    code = str(result.error.get("code") or "HOST_PHASE_FAILED")
                outcome = ("prompt_budget_exceeded" if code in {"PROMPT_BUDGET_EXCEEDED", "PROMPT_EXCEEDS_PROVIDER_BUDGET"} else
                           "skipped_budget" if "BUDGET" in code or code == "USAGE_UNOBSERVED" else
                           "cancelled" if "CANCEL" in code else "access_failed")
                row["failure_code"] = code
            else:
                continue
            row["outcome"] = outcome
            if outcome in {"supported_web", "refuted_web", "conflicting", "no_qualifying_web", "target_omitted"}:
                row.pop("failure_code", None)
            row["after_class"] = next((c.get("verification_class") for c in result.claims if c["claim_id"] == cid), None)
            row["latest_proposition_id"] = next((c.get("proposition_id") for c in result.claims if c["claim_id"] == cid), None)
            _proposition_transition(row, result.evidence, row["latest_proposition_id"])
            if outcome in {"supported_web", "refuted_web", "conflicting"}:
                for followup in result.followups:
                    if followup.get("followup_id") == row["followup_id"]:
                        followup["state"] = "requested" if outcome == "conflicting" else "resolved"
    rows = list(block["targets"].values())
    block["coverage"] = ("not_applicable" if not rows else
        "complete" if all(r["outcome"] not in {"pending", "skipped_budget", "cancelled", "prompt_budget_exceeded", "target_omitted", "access_failed"} for r in rows) else "partial")
    block["outcome_counts"] = {name: sum(r["outcome"] == name for r in rows)
                              for name in sorted({r["outcome"] for r in rows})}
    block["selected_target_ids"] = sorted(block["targets"])
    rejected = {aid for batch in block["branches"].values() for aid in batch.get("dispatch_rejected_attempt_ids", [])}
    not_submitted = {a.attempt_id for a in result.attempts if _terminal_before_prompt(a)}
    observed = {a.attempt_id for a in result.attempts if a.attempt_id not in rejected | not_submitted and
        (a.receipt or a.status == "COMPLETED" or ((a.outcome or {}).get("details") or {}).get("total_tokens") is not None)}
    started = {a.attempt_id for a in result.attempts if a.started_at and a.attempt_id not in rejected}
    block["attempted_target_ids"] = sorted(r["claim_id"] for r in rows if started.intersection(r["attempt_ids"]))
    block["executed_target_ids"] = sorted(r["claim_id"] for r in rows if observed.intersection(r["attempt_ids"]))
    block["pre_prompt_not_submitted_attempt_ids"] = sorted(not_submitted)
    block["execution_basis"] = "retained_provider_observation_excluding_native_terminal_before_prompt; backend_dispatch_otherwise_unknown"
    incomplete = {"pending", "skipped_budget", "cancelled", "prompt_budget_exceeded", "target_omitted", "access_failed"}
    block["settled_target_ids"] = sorted(r["claim_id"] for r in rows if r["outcome"] not in incomplete)
    block["remaining_target_ids"] = sorted(r["claim_id"] for r in rows if r["outcome"] in incomplete)
    # The checkpoint carries the same derived view as final read-back; raw
    # receipts and the controller's budget meter remain the sole inputs.
    view = receipt_block({"telemetry": {"web_followup": block, "search_plan": result.telemetry.get("search_plan")},
        "attempts": [a.to_dict() for a in result.attempts], "branches": [b.to_dict() for b in result.branches],
        "provider_receipts": result.provider_receipts, "roster_bindings": result.roster_bindings,
        "sources": result.sources, "evidence": result.evidence, "claims": result.claims,
        "source_aliases": result.source_aliases}, None)
    block["metrics"] = view["metrics"]


def _proposition_transition(row: dict[str, Any], evidence: Any, current: str | None) -> None:
    if current == row["original_proposition_id"]:
        return
    original = {e.get("scope") for e in evidence if e["evidence_id"] in row["original_evidence_ids"]}
    after = {e.get("scope") for e in evidence if e.get("claim_id") == row["claim_id"]}
    row["proposition_transition"] = {"from": row["original_proposition_id"], "to": current,
        "reason": "evidence_scope_expanded" if original < after else "native_identity_recomputed"}


def receipt_block(result: Mapping[str, Any], contract: Mapping[str, Any] | None, *,
                  final_claims: Any = None) -> dict[str, Any] | None:
    """Project retained history and unique attempt/claim sets onto the published subset."""
    block = deepcopy((result.get("telemetry") or {}).get("web_followup"))
    if not isinstance(block, dict):
        return None
    published = {row["claim_id"] for row in (contract or {}).get("claims", [])}
    published_packets = {row["evidence_id"] for row in (contract or {}).get("evidence_packets", [])}
    block["claims_basis"] = "published_contract" if contract is not None else "ledger"
    final = {row["claim_id"]: row.get("proposition_id") for row in final_claims or []}
    for cid, row in block["targets"].items():
        row["published"] = cid in published
        row["publication_outcome"] = "published" if cid in published else "omitted_from_publication"
        row["published_evidence_ids"] = sorted(published_packets & set(
            row["original_evidence_ids"] + row["new_evidence_ids"]))
        if final_claims is not None:
            row["final_proposition_id"] = final.get(cid)
            row["final_proposition_basis"] = "research_record"
            _proposition_transition(row, result.get("evidence", []), final.get(cid))
    bindings = result.get("roster_bindings") or {}
    branches = {row["branch_id"]: row for row in result.get("branches", [])}
    receipts = {row["attempt_id"]: row for row in result.get("provider_receipts", []) if row.get("attempt_id")}
    rejected = {aid for batch in block["branches"].values() for aid in batch.get("dispatch_rejected_attempt_ids", [])}
    members: dict[str, Any] = {}
    run_attempts: dict[str, Mapping[str, Any]] = {}
    run_phases: dict[str, dict[str, Mapping[str, Any]]] = {}
    for attempt in result.get("attempts", []):
        aid, bid = attempt["attempt_id"], attempt["branch_id"]
        if aid in rejected:
            continue
        receipt = dict(attempt.get("receipt") or receipts.get(aid) or {})
        if not receipt and not attempt.get("started_at"):
            continue
        details = (attempt.get("outcome") or {}).get("details") or {}
        if not isinstance(receipt.get("total_tokens"), int) and isinstance(details.get("total_tokens"), int):
            receipt["total_tokens"] = details["total_tokens"]
        if not receipt.get("tool_receipts") and attempt.get("tool_receipts"):
            receipt["tool_receipts"] = attempt["tool_receipts"]
        member = str((bindings.get(bid) or {}).get("member_id") or
            (bindings.get((branches.get(bid) or {}).get("parent_branch_id")) or {}).get("member_id") or "principal")
        purpose = phase_purpose(bid)
        selected = members.setdefault(member, {"phases": {}, "target_claims": 0})
        phase = selected["phases"].setdefault(purpose, {"attempts": {}})
        phase["attempts"][aid] = receipt or {}
        run_attempts[aid] = receipt or {}
        run_phases.setdefault(purpose, {})[aid] = receipt or {}

    def counters(attempts: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        from .search_plan import observe_plan_calls
        calls: dict[tuple[str, ...], dict[str, Any]] = {}
        conflicts: dict[tuple[str, ...], dict[str, Any]] = {}
        fallbacks = []
        terminal = {"completed": "success", "success": "success", "failed": "failure",
                    "error": "failure", "denied": "failure"}
        for aid, receipt in attempts.items():
            for index, row in enumerate(receipt.get("tool_receipts") or []):
                name = row.get("tool_name")
                if name in {"XSearch", "WebSearch", "WebFetch"}:
                    sid, cid = receipt.get("session_id"), row.get("call_id")
                    missing = [field for field, value in (("session_id", sid), ("call_id", cid))
                               if not isinstance(value, str) or not value]
                    key = ("native", sid, cid) if not missing else ("attempt_index", aid, str(index))
                    if missing:
                        fallbacks.append({"attempt_id": aid, "receipt_index": index, "missing_fields": missing})
                    current = calls.get(key)
                    if current is None:
                        calls[key] = {**row, "call_id": digest(key)}
                        continue
                    changed = [field for field in ("tool_name", "arguments_sha256", "result_sha256")
                        if current.get(field) not in (None, "") and row.get(field) not in (None, "")
                        and current[field] != row[field]]
                    old_status, new_status = current.get("status"), row.get("status")
                    if old_status in terminal and new_status in terminal and terminal[old_status] != terminal[new_status]:
                        changed.append("status")
                    if changed:
                        conflict = conflicts.setdefault(key, {"session_id": sid, "call_id": cid,
                            "conflicting_fields": [], "observations": []})
                        conflict["conflicting_fields"] = sorted(set(conflict["conflicting_fields"]) | set(changed))
                        conflict["observations"].append({"attempt_id": aid,
                            "previous": {field: current.get(field) for field in changed},
                            "observed": {field: row.get(field) for field in changed}})
                    for field in ("arguments_sha256", "result_sha256"):
                        if current.get(field) in (None, "") and row.get(field) not in (None, ""):
                            current[field] = row[field]
                    # A later partial full-export row must not erase an already
                    # observed terminal state. Conflicting terminal states stay unknown.
                    if new_status is not None and (old_status not in terminal or new_status in terminal):
                        current["status"] = new_status
        for key, conflict in conflicts.items():
            calls[key]["status"] = "unverified"
            if "tool_name" in conflict["conflicting_fields"]:
                calls[key]["tool_name"] = None
        observed = observe_plan_calls(None, list(calls.values()))
        known = [r["total_tokens"] for r in attempts.values()
                 if isinstance(r.get("total_tokens"), int) and not isinstance(r["total_tokens"], bool)]
        provider_calls = [r["provider_call_count"] for r in attempts.values()
            if isinstance(r.get("provider_call_count"), int) and not isinstance(r["provider_call_count"], bool)]
        return {"provider_calls": sum(provider_calls) if len(provider_calls) == len(attempts) else None,
                "provider_calls_observed": sum(provider_calls), "invoked_attempts": len(attempts),
                "attempt_ids": sorted(attempts),
                "tool_call_counts_basis": "session_id+call_id; missing identity uses attempt_id+receipt_index",
                "tool_call_counts_status": "unverified" if conflicts else "identity_fallback" if fallbacks else "observed",
                "observed_tool_call_identities": len(calls),
                "unclassified_tool_call_identities": sum(row.get("tool_name") is None for row in calls.values()),
                "tool_call_identity_conflicts": list(conflicts.values()),
                "tool_call_identity_fallbacks": fallbacks,
                "tool_calls": observed["attempted_calls"],
                **{key: observed[key] for key in ("attempted_calls", "completed_calls", "failed_calls")},
                "observed_tokens": sum(known), "total_tokens": sum(known) if len(known) == len(attempts) else None,
                "usage_unobserved_attempts": len(attempts) - len(known)}

    packet_dispositions = {e["evidence_id"]: e.get("disposition") for e in result.get("evidence", [])}
    published_evidence = [{**e, "disposition": packet_dispositions.get(e["evidence_id"])}
                          for e in (contract or {}).get("evidence_packets", [])]
    published_class_by_id = {cid: verification_class_from_profile(claim_evidence_profile(cid,
        evidence=published_evidence,
        sources=result.get("sources", []))) or "unclassified" for cid in published}
    published_classes = list(published_class_by_id.values())

    for mid, member in members.items():
        member["target_claims"] = sum(row["member_id"] == mid for row in block["targets"].values())
        member["phases"] = {phase: counters(data["attempts"]) for phase, data in member["phases"].items()}
        plan = ((result.get("telemetry") or {}).get("search_plan") or {}).get("members", {}).get(mid) or {}
        member.update({key: deepcopy(plan.get(key)) for key in ("first_attempt", "final_compliance", "attempt_count")})
        discovered = {s["source_id"] for s in result.get("sources", []) if mid in (s.get("discovered_by") or [])}
        member["unique_discovered_sources"] = len(discovered)
        member["retained_x_sources"] = sum(s["source_id"] in discovered and origin_for_source(s) == "x"
                                           for s in result.get("sources", []))
        owned = {c["claim_id"] for c in result.get("claims", []) if
                 (bindings.get(c.get("owner_branch_id")) or {}).get("member_id", "principal") == mid}
        member["published_unique_propositions"] = len({final[cid] for cid in published & owned if final.get(cid)}) if final_claims is not None else None
        member_classes = [published_class_by_id[cid] for cid in published & owned]
        member["published_claim_classes"] = {name: member_classes.count(name) for name in sorted(set(member_classes))} if contract is not None else None
    block["metrics"] = {"members": members, "run": {**counters(run_attempts),
        "phases": {purpose: counters(attempts) for purpose, attempts in run_phases.items()},
        "target_claims": len(block["targets"]), "published_targets": len(published & set(block["targets"])),
        "unique_sources": len({s["source_id"] for s in result.get("sources", [])}),
        "unique_canonical_artifacts": len({s["artifact_ref"]["sha256"] for s in result.get("sources", [])
            if (s.get("artifact_ref") or {}).get("sha256")}),
        "independent_corroboration": "not_assessed",
        "published_unique_propositions": len({final[cid] for cid in published if final.get(cid)}) if final_claims is not None else None,
        "retained_x_sources": len({s["source_id"] for s in result.get("sources", []) if origin_for_source(s) == "x"}),
        "published_claim_classes": {name: published_classes.count(name) for name in sorted(set(published_classes))}
            if contract is not None else None}}
    return block
