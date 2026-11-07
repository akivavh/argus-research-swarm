"""Central adaptive topology controller.

Legacy/dynamic runs may start with one principal worker and promote branches
from validated provider proposals.  ``CLIENT_SELECTED`` runs materialize an
exact client roster instead: a synthetic logical root with no provider call and
one physical session per roster member.  Independent roster members share one
invoke wave; they do not wait on calibrated capacity.  Workers cannot add,
remove or replace roster members.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from copy import deepcopy, copy
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .archive import semantic_event_id
from .contracts.policy import (
    CAPABILITIES,
    PolicyViolation,
    bounded_absence_claims,
    canonical_url,
    disposition_for,
    is_social_url,
    source_may_support_world_claim,
    unresolved_claim_search_breadth,
    validate_request_mapping,
)
from .adversarial_verification import (
    attach_verification_classes,
    chunk_batches,
    map_verdicts,
    normalize_verification as normalize_verification_block,
    pack_batch_objective,
    request_verification_enabled,
    results_by_claim_from_output,
    sample_propositions,
    survival_block,
    verification_branch_id,
)
from .intake import effective_branch_budget
from .contracts.shared_v1 import ledger_event_hash
from .lots import (
    BATCHES_SYNTHESIS_BRANCH_ID,
    assign_lots_to_members,
    build_partition_shape,
    documents_for_lot,
    seed_urls_for_lot,
)
from .prefixed_ids import safe_id as _safe_id
from .proposition_identity import apply_proposition_identity
from .provider import (
    Provider,
    ProviderArtifact,
    ProviderError,
    ProviderInvocation,
    ProviderReceipt,
    ProviderResult,
    REQUESTED_MODEL,
    concrete_tool_retry_instruction,
    fresh_session_tool_instruction,
    assigned_off_lot_retry_instruction,
    TOOL_CONTRACT_ASSIGNED,
    TOOL_CONTRACT_NONE,
    TOOL_CONTRACT_WEB,
    WEB_TOOLS,
    WorkerOutput,
    load_durable_completed_attempt,
)
from .source_origin import (
    DISCOVERY_KINDS,
    annotate_coverage_origins,
    annotate_source_origins,
    claim_evidence_profile,
    discovery_origin_from_profile,
    origin_for_source,
    sources_by_id,
    summarize_sources_by_origin,
    tool_call_counts,
    web_url_discovery_metrics,
    verification_class_from_profile,
)
from .tool_policy import (
    RETRIEVAL_NONE,
    TOOL_POLICY_VIOLATION,
    normalize_retrieval,
    resolve_allowed_native_tools,
    retrieval_intent,
    unknown_tool_policy_members,
)
from .retention import RetainedArtifact, RetentionError, RetentionStore
from .mcp_readiness import MCP_FAILURE_CODES, MCP_INFRA_RETRY_CODES, validate_mcp_readiness
from .grok_isolation import PAPER_SEARCH_MCP_SERVER_NAME
from .web_followup import (
    BRANCH_PREFIX as WEB_FOLLOWUP_PREFIX, phase_purpose,
    freeze_manifest, update_outcomes as update_web_followup, digest as followup_digest,
    text_sha256,
)
from .models import (
    CatalogError,
    EvidenceBranch,
    FOLLOWUP_RESPONSE_SCHEMA,
    InputLifecycleState,
    IntakeError,
    InputRequestKind,
    PendingInputRequest,
    ResearchInputBinding,
    ResearchMode,
    validate_branch_attempt,
    validate_evidence_branch,
    validate_pending_input_request,
    validate_profile_ref,
    validate_research_input_binding,
    validate_specialist_profile_snapshot,
    is_batch_mode,
)
from .roster import validate_roster
from .routing import choose_route


TERMINAL_STATES = frozenset({"COMPLETED", "BLOCKED", "FAILED", "CANCELLED"})
_ATTEMPT_TERMINAL_STATUSES = frozenset(
    {"COMPLETED", "FAILED", "AMBIGUOUS", "BLOCKED_MODEL_OR_TRACE", "CANCELLED"}
)
ROSTER_ROOT_BRANCH_ID = "branch:roster-root"
INITIAL_PHASE_EMPTY_STOP_REASONS = frozenset({"in_progress", "tooling"})
CONTRACT_RETRY_CODES = frozenset(
    {"INITIAL_PHASE_EMPTY", "SOURCE_PARENT_MISSING", "WORKER_OUTPUT_MISSING", "SEARCH_PLAN_NOT_FOLLOWED"}
)
EMPTY_LENS_RETRY_CODES = frozenset({"INITIAL_PHASE_EMPTY", "WORKER_OUTPUT_MISSING"})
# Sealed cap of empty-lens attempts (first miss + in-session resumes).
# Issue #211: five attempts. The first opens the session; every later
# retry resumes it. A preset parks PARTIAL_ROSTER instead of reassigning.
# Issue #184: the second attempt of a zero-tool streak resumes the session
# with one host WebSearch. If that resume is still empty, later attempts
# open a new session so a profile that says "ignore later messages" cannot
# veto the call. A preset's fifth attempt reassigns onto a sibling. A
# tool-using empty payload on a roster without a preset still uses the
# fifth attempt as that reassignment.
EMPTY_LENS_ATTEMPT_CAP = 5
EMPTY_LENS_RETRY_INSTRUCTION = (
    "Your first action must be a WebSearch or XSearch tool call. "
    "Do not emit any text, plan, or JSON until that tool has returned."
)
# Issue #184: an in-cap retry must not repeat that nag.
EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION = (
    "Emit claims or gaps from the URLs already retrieved. "
    "Do not start a new search. Record a gap where the evidence is missing."
)


def seeded_retry_instruction(queries: Sequence[str], tool: str = "WebSearch") -> str:
    """In-session retry after a zero-tool plan. The profile does not supply the call."""

    return concrete_tool_retry_instruction(queries, tool)


_X_OPERATOR = re.compile(r"\b(?:from|to|min_faves|min_retweets|min_replies|filter|lang|since|until):\S")
_X_MISSION = re.compile(r"\bx\.com\b|\btwitter\b|\bX (?:discovery|search|posts?|first)\b", re.I)


def retry_search_tool(
    allowed: frozenset[str] | None, mission: str, queries: Sequence[str]
) -> str:
    """Search tool named by the empty-lens retry (issue #269).

    XSearch when the member cannot call WebSearch, or when the mission or its
    starter queries start from X; otherwise WebSearch, as before.
    """

    can = (lambda name: allowed is None or name in allowed)
    x_first = bool(_X_MISSION.search(mission or "")) or any(_X_OPERATOR.search(q) for q in queries)
    if can("XSearch") and (x_first or not can("WebSearch")):
        return "XSearch"
    return "WebSearch"


def reassign_retry_instruction(sibling_branch_id: str, mission: str) -> str:
    target = sibling_branch_id or "a sibling that already has claims"
    text = " ".join((mission or "the lens mission").split())[:240]
    return (
        "Reassigned mission: continue this mission on the sibling that already has claims "
        f"({target}). Mission: {text} "
        "Emit claims or gaps for this mission from those sibling sources. "
        "Do not repeat the previous empty plan."
    )


def _tool_receipt_rows(receipt: Any) -> list[Mapping[str, Any]]:
    raw = getattr(receipt, "tool_receipts", None)
    if raw is None and isinstance(receipt, Mapping):
        raw = receipt.get("tool_receipts")
    if not isinstance(raw, (list, tuple)):
        return []
    return [row for row in raw if isinstance(row, Mapping)]


def _result_urls_from_receipt(receipt: Any) -> list[str]:
    urls: list[str] = []
    for row in _tool_receipt_rows(receipt):
        for url in row.get("result_urls") or []:
            if isinstance(url, str) and (
                url.startswith("http://") or url.startswith("https://")
            ):
                if url not in urls:
                    urls.append(url)
    return urls
# Canary rs_01M1256SB3TCKM0VX120Z9KD1Q: the schema leaves stop_reason open
# (the model writes phrases, not the two literals). Treat progress titles as
# unfinished without closing the field on an enum the provider can ignore.
_UNFINISHED_STOP_PREFIXES = (
    "in progress",
    "starting",
    "reading assigned",
    "inspecting",
    "continuing",
)
# Canary rs_01M12GCEZA0SZJD406Z4CY8RKC: Grok offloaded a 150-207 KB prompt
# and requested its missing input. A truncated page/appendix is a source gap,
# not evidence that the worker's own prompt or assigned lot is unfinished.
_UNFINISHED_STOP_TOKENS = ("offload", "truncat", "before emitting")
_UNREAD_INPUT_DESCRIPTIONS = (
    "offloaded prompt",
    "truncated prompt",
    "truncated local snapshot",
)


def _dataclass_init_kwargs(cls: type, row: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {item.name for item in fields(cls)}
    return {key: value for key, value in dict(row).items() if key in allowed}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_stop_reason(stop: str) -> str:
    return " ".join(
        stop.strip().casefold().replace("_", " ").replace("-", " ").split()
    )


def _stop_reason_is_unfinished(stop: str) -> bool:
    """True when stop_reason names a plan or in-progress title, not a finished one.

    Exact literals stay (in_progress, tooling). The canary also wrote
    'Starting local-source analysis' and cousins; those must retry too.
    """

    raw = str(stop or "").strip()
    if not raw:
        return False
    if raw in INITIAL_PHASE_EMPTY_STOP_REASONS:
        return True
    normalized = _normalize_stop_reason(raw)
    if normalized in {"in progress", "tooling"}:
        return True
    if any(token in normalized for token in _UNFINISHED_STOP_TOKENS):
        if "before emitting" in normalized:
            return True
        if normalized.startswith("need ") and any(
            description in normalized for description in _UNREAD_INPUT_DESCRIPTIONS
        ):
            return True
    if normalized.endswith(" started"):
        return True
    return any(normalized.startswith(prefix) for prefix in _UNFINISHED_STOP_PREFIXES)


def _worker_output_fails_contract(
    output: Mapping[str, Any],
    *,
    assigned_local_documents: bool = False,
) -> bool:
    """True when a finished-looking lens left no ingestible contract payload.

    A retrieved source with neither a claim nor a gap spent the lens and
    wrote nothing a downstream run can ingest. A payload with no retrieved
    sources is not this miss: when tools ran, that payload is the empty-lens
    retry. A gap is the explicit nothing-to-report. A BATCHES worker that
    was handed local_source_documents is not a search: zero claims and zero
    gaps means it did not look at its lot.
    """

    claims = output.get("claims") or []
    gaps = output.get("gaps") or []
    if claims or gaps or output.get("verification_results"):
        return False
    if assigned_local_documents:
        return True
    sources = output.get("sources") or []
    return any(
        isinstance(row, Mapping) and row.get("access_state") == "retrieved"
        for row in sources
    )


def _executed_payload_is_empty(output: Mapping[str, Any]) -> bool:
    """True when the payload has nothing a downstream run can ingest.

    The schema cannot say "open sources were checked and there is nothing
    to report" except with a gap. ``stop_reason`` is a free string, so the
    title is not that declaration. A branch proposal or a coverage row is a
    structured result, not this miss. Issue #234's bare ``searching`` title
    is this same empty payload, not another prefix.
    """

    if (
        output.get("claims")
        or output.get("gaps")
        or output.get("verification_results")
        or output.get("branch_proposals")
        or output.get("coverage")
    ):
        return False
    sources = output.get("sources") or []
    return not any(
        isinstance(row, Mapping) and row.get("access_state") == "retrieved"
        for row in sources
    )


def _receipt_tool_count(receipt: Any) -> int:
    """Count executed tool receipts. A named tool is not a call.

    ``tool_names`` can list a tool the trace only defined (canary
    rs_01M3Y6277H27S6MDKJAFJQFXQ5 named WebFetch and executed nothing).
    """

    if receipt is None:
        return 0
    return len(_tool_receipt_rows(receipt))


def _receipt_is_empty_cli_end_turn(receipt: Any) -> bool:
    """True when a finished CLI envelope announced work and called no tools.

    The resume turn for this miss is the short execute-now prompt. Other
    empty-lens retries resume the session with the strategy prompt.
    """

    if receipt is None or _receipt_tool_count(receipt) != 0:
        return False
    if isinstance(receipt, Mapping):
        reasons = receipt.get("cli_stop_reasons") or ()
        termination = receipt.get("termination_reason")
    else:
        reasons = getattr(receipt, "cli_stop_reasons", ()) or ()
        termination = getattr(receipt, "termination_reason", None)
    if tuple(str(item) for item in reasons) != ("end_turn",):
        return False
    return termination not in {"timeout", "trace_export_timeout"}


def initial_phase_empty_retry_step(
    output: Mapping[str, Any],
    receipt: Any,
    *,
    assigned_local_documents: bool = False,
) -> str | None:
    """Return the retry instruction when this output is INITIAL_PHASE_EMPTY.

    Pure: no writes to the controller result. Intra-wave retry dispatch and
    `_fail_initial_phase_empty` must share this decision so a retry is never
    sent for one reason and recorded for another.

    The worker schema leaves `stop_reason` a free string. Classification is
    the literal set, `_stop_reason_is_unfinished`, an executed tool receipt
    whose payload has no claims, gaps, verification results, proposals,
    coverage, or retrieved sources, and the structural fallback of zero
    executed receipts and no
    claims. The prefix list is not extended for new verbs. Named tools are
    not that fallback.
    """

    if _worker_output_fails_contract(
        output, assigned_local_documents=assigned_local_documents
    ):
        if assigned_local_documents:
            return (
                "Read the assigned documents in the prompt and emit claims or gaps."
            )
        return EMPTY_LENS_RETRY_INSTRUCTION
    stop = str(output.get("stop_reason") or "").strip()
    if assigned_local_documents and _stop_reason_is_unfinished(stop):
        return "Read the assigned documents in the prompt and emit claims or gaps."
    if receipt.tool_contract == TOOL_CONTRACT_NONE:
        return None
    tools = _receipt_tool_count(receipt)
    if tools > 0 and _executed_payload_is_empty(output):
        return EMPTY_LENS_RETRY_INSTRUCTION
    num_turns = receipt.num_turns
    claims = output.get("claims") or []
    if tools == 0 and not claims:
        if num_turns is not None and num_turns <= 1:
            return EMPTY_LENS_RETRY_INSTRUCTION
        if receipt.provider == "grok-cli":
            return EMPTY_LENS_RETRY_INSTRUCTION
    if _stop_reason_is_unfinished(stop):
        return EMPTY_LENS_RETRY_INSTRUCTION
    return None


def _branch_budget_enabled(request: Mapping[str, Any]) -> bool:
    """True when the sealed budget authorizes any branch expansion at all.

    `None` on an axis is the explicit "no cap" declaration and turns the budget
    on; `0` is a cap of zero. All zeros stays off.
    """

    budget = effective_branch_budget(request.get("branch_budget"))
    return any(
        budget[key] is None or budget[key] > 0
        for key in ("max_per_lens", "max_total", "max_waves")
    )


def _branch_budget_cap(value: int | None) -> int:
    """Resolve one sealed axis to a comparable cap.

    Only an explicit `None` ("no cap") becomes unbounded. A `0` stays `0`.
    """

    return 10**9 if value is None else int(value)


def _proposal_question_key(_capability: str, objective: str) -> str:
    return " ".join(str(objective).strip().casefold().split())


def _serialise(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _serialise(child) for key, child in asdict(value).items()}
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, Mapping):
        return {str(key): _serialise(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialise(child) for child in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _request_mapping(request: Any, *, legacy: bool = False) -> dict[str, Any]:
    if hasattr(request, "to_dict"):
        payload = request.to_dict()
    elif is_dataclass(request):
        payload = asdict(request)
    elif isinstance(request, Mapping):
        payload = dict(request)
    else:
        raise ControllerError("INVALID_RESEARCH_REQUEST", "request must be a mapping")
    validate_request_mapping(payload)
    from .search_plan import normalize_search_plan
    if "search_plan" in payload:
        payload["search_plan"] = normalize_search_plan(payload["search_plan"])
    elif not legacy:
        payload["search_plan"] = normalize_search_plan()
    if not legacy:
        if "native_workflow" in payload:
            from .native_workflow_options import normalize_native_workflow

            payload["native_workflow"] = normalize_native_workflow(payload["native_workflow"], payload)
            payload["schema_version"] = "research-request.v1.4"
        else:
            payload["schema_version"] = "research-request.v1.3"
    payload["mode"] = str(payload.get("mode", "AUTO")).upper()
    payload["visibility"] = str(payload.get("visibility", "shared")).casefold()
    payload.setdefault("constraints", [])
    payload.setdefault("seed_urls", [])
    payload.setdefault("local_sources", [])
    try:
        payload["retrieval"] = normalize_retrieval(payload.get("retrieval"))
    except IntakeError as exc:
        raise ControllerError("INVALID_RESEARCH_REQUEST", str(exc)) from exc
    try:
        verification = normalize_verification_block(payload.get("verification"))
    except IntakeError as err:
        raise ControllerError("INVALID_RESEARCH_REQUEST", str(err)) from err
    if verification is not None:
        payload["verification"] = verification
    else:
        payload.pop("verification", None)
    return payload


def resolve_registered_source_id(
    registered_ids: Collection[str] | Mapping[str, Any],
    source_aliases: Mapping[str, str],
    source_id: str | None,
) -> str | None:
    """Resolve a source_id onto a node already registered in this run.

    Same-run only. Follows ``source_aliases`` until the target is already in
    ``registered_ids``. Does not invent ids, does not look at other runs, and
    does not accept an alias whose target was never observed. A source already
    in the registry wins even if an alias also exists.
    """

    if not source_id:
        return None
    current = source_id
    seen: set[str] = set()
    while current not in registered_ids:
        if current in seen:
            return None
        seen.add(current)
        aliased = source_aliases.get(current)
        if not aliased or aliased == current:
            return None
        current = aliased
    return current


def canonical_registered_source_id(
    registered_ids: Collection[str] | Mapping[str, Any],
    source_aliases: Mapping[str, str],
    source_id: str | None,
) -> str | None:
    """Follow aliases to the surviving registered node.

    Unlike ``resolve_registered_source_id``, a registered id that is itself
    aliased onto another registered id yields the alias target. Parent
    pointers must name that survivor: a seed still sitting in a stale
    ``source_index`` is not the canonical node after content-dedupe.
    """

    if not source_id:
        return None
    current = source_id
    seen: set[str] = set()
    while current not in seen:
        seen.add(current)
        aliased = source_aliases.get(current)
        if not aliased or aliased == current:
            break
        current = aliased
    if current in registered_ids:
        return current
    return resolve_registered_source_id(registered_ids, source_aliases, source_id)


def is_numbered_seed_id(source_id: str) -> bool:
    prefix = "source:seed:"
    return source_id.startswith(prefix) and source_id[len(prefix) :].isdigit()


def is_invented_seed_label(source_id: str) -> bool:
    return source_id.startswith("source:seed:") and not is_numbered_seed_id(source_id)


def rewrite_registered_parent_ids(
    sources: list[dict[str, Any]],
    source_index: Mapping[str, Any],
    source_aliases: Mapping[str, str],
) -> None:
    """Rewrite dangling parent pointers onto a registered same-run alias target.

    A canonical node has no parent. Resolving an alias onto the node's own id
    stores ``parent_source_id: None`` instead of a self-parent, even when the
    aliased parent id is still in ``source_index``. A stored self-parent
    (parent already equal to the node) is left for subgraph validation of the
    proposal that introduced it.
    """

    for source in sources:
        parent = source.get("parent_source_id")
        if not parent:
            continue
        source_id = str(source["source_id"])
        if parent == source_id:
            continue
        resolved = canonical_registered_source_id(
            source_index, source_aliases, parent
        )
        if resolved == source_id:
            source["parent_source_id"] = None
        elif resolved is not None:
            source["parent_source_id"] = resolved
        elif parent not in source_index and is_invented_seed_label(parent):
            source["parent_source_id"] = None


def _canonical_locator(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        return canonical_url(url)
    except PolicyViolation:
        return url.strip()


def _member_id_for_branch(result: ControllerResult, branch: DynamicBranch) -> str | None:
    binding = result.roster_bindings.get(branch.branch_id)
    if isinstance(binding, Mapping) and binding.get("member_id"):
        return str(binding["member_id"])
    return None


def _record_discovered_by(node: dict[str, Any], member_id: str | None) -> None:
    """Append a discovering member on the canonical node. Unknown stays empty."""

    if not member_id:
        return
    current = node.get("discovered_by")
    if not isinstance(current, list):
        current = []
    if member_id not in current:
        current.append(member_id)
    node["discovered_by"] = current


def bind_discovered_via(
    sources: list[dict[str, Any]],
    source_aliases: Mapping[str, str] | None = None,
    journal_events: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Host-bind discovered_via from lead URLs and discovery parents.

    Distinct from ``parent_source_id`` (fetch chain). A retrieved URL that
    first appeared on a lead/signal, or whose parent is a discovery/x node,
    points at that discovering source. Self-links are stored as null.
    """

    aliases = dict(source_aliases or {})
    by_id = {str(item["source_id"]): item for item in sources if item.get("source_id")}
    lead_by_url: dict[str, str] = {}

    def _resolve(source_id: str | None) -> str | None:
        if not source_id:
            return None
        current = aliases.get(source_id, source_id)
        return current if current in by_id else None

    def _remember_lead(url: str | None, source_id: str | None) -> None:
        key = _canonical_locator(url)
        resolved = _resolve(source_id)
        if key and resolved:
            lead_by_url.setdefault(key, resolved)

    for event in journal_events:
        if not isinstance(event, Mapping):
            continue
        if event.get("event_type") not in {"lead_extracted", "signal_observed"}:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        url = payload.get("url") if isinstance(payload.get("url"), str) else None
        source_id = payload.get("source_id") if isinstance(payload.get("source_id"), str) else None
        _remember_lead(url, source_id)
    for source in sources:
        if source.get("kind") not in DISCOVERY_KINDS:
            continue
        url = source.get("url") if isinstance(source.get("url"), str) else None
        _remember_lead(url, str(source.get("source_id") or ""))

    for source in sources:
        source_id = str(source.get("source_id") or "")
        url_key = _canonical_locator(
            source.get("url") if isinstance(source.get("url"), str) else None
        )
        via: str | None = None
        lead_id = lead_by_url.get(url_key) if url_key else None
        if lead_id and lead_id != source_id:
            via = lead_id
        parent = source.get("parent_source_id")
        parent_id = _resolve(str(parent) if parent else None)
        parent_node = by_id.get(parent_id) if parent_id else None
        if via is None and parent_node is not None and parent_id != source_id:
            parent_kind = parent_node.get("kind")
            parent_origin = parent_node.get("origin") or origin_for_source(parent_node)
            if parent_kind in DISCOVERY_KINDS or parent_origin == "x":
                via = parent_id
            elif lead_id == source_id:
                via = parent_id
        if via == source_id:
            via = None
        source["discovered_via"] = via


ONLY_X_FOLLOWUP_GAP = (
    "only_x claim needs a web verification packet on the same claim, "
    "or an explicit followup_required mark."
)


def append_ledger_revision(
    result: ControllerResult,
    claim_id: str,
    *,
    reason: str | None = None,
) -> dict[str, Any] | None:
    from .contracts.eligibility import (
        apply_packet_eligibility,
        packet_supports_adopt,
        packet_supports_reject,
    )

    packets = [row for row in result.evidence if row["claim_id"] == claim_id]
    sources_by_id = {
        str(row["source_id"]): row
        for row in result.sources
        if isinstance(row, dict) and row.get("source_id")
    }
    for row in packets:
        apply_packet_eligibility(row, sources_by_id.get(str(row.get("source_id"))))
    decisive = {row["disposition"] for row in packets}
    if "adopt" in decisive and "reject" in decisive:
        disposition = (
            "followup_required"
            if any(
                row["claim_id"] == claim_id and row.get("state") == "requested"
                for row in result.followups
            )
            else "unknown"
        )
    elif "reject" in decisive:
        disposition = "reject"
    elif "adopt" in decisive:
        disposition = "adopt"
    elif "followup_required" in decisive:
        disposition = "followup_required"
    else:
        disposition = "unknown"
    previous = next(
        (row for row in reversed(result.ledger_revisions) if row["claim_id"] == claim_id),
        None,
    )
    def _source_for(packet: Mapping[str, Any]) -> dict[str, Any] | None:
        return sources_by_id.get(str(packet.get("source_id")))

    if disposition == "adopt":
        eligible_support = [
            row["evidence_id"]
            for row in packets
            if row.get("evidence_relation") == "supports"
            and packet_supports_adopt(row, _source_for(row)).eligible
        ]
        if not eligible_support:
            disposition = "followup_required"
            evidence_ids = sorted(row["evidence_id"] for row in packets)
        else:
            evidence_ids = sorted(
                row["evidence_id"]
                for row in packets
                if row.get("evidence_relation") != "supports"
                or packet_supports_adopt(row, _source_for(row)).eligible
            )
    elif disposition == "reject":
        eligible_contra = [
            row["evidence_id"]
            for row in packets
            if row.get("evidence_relation") == "contradicts"
            and packet_supports_reject(row, _source_for(row)).eligible
        ]
        if not eligible_contra:
            disposition = "followup_required"
            evidence_ids = sorted(row["evidence_id"] for row in packets)
        else:
            evidence_ids = sorted(
                row["evidence_id"]
                for row in packets
                if row.get("evidence_relation") != "contradicts"
                or packet_supports_reject(row, _source_for(row)).eligible
            )
    else:
        evidence_ids = sorted(row["evidence_id"] for row in packets)
    if (
        previous
        and previous["evidence_ids"] == evidence_ids
        and previous["disposition"] == disposition
    ):
        return None
    ordinal = 1 + sum(row["claim_id"] == claim_id for row in result.ledger_revisions)
    event = {
        "event_id": _safe_id("ledger", f"{result.run_id}:{claim_id}:{ordinal}"),
        "event_type": "append" if previous is None else "revision",
        "occurred_at": _utc_now(),
        "claim_id": claim_id,
        "disposition": disposition,
        "evidence_ids": evidence_ids,
        "actor": "research-swarm-controller-v1",
        "rule_id": "SOURCE-FIRST-EXACT-CITATION-SEMANTIC-V1",
        "previous_event_id": previous["event_id"] if previous else None,
        "previous_event_hash": previous["event_hash"] if previous else None,
        "event_hash": "0" * 64,
        "reason": reason
        or (
            "Conflicting decisive material remains unresolved."
            if "adopt" in decisive and "reject" in decisive
            else "Disposition recomputed from all host-validated evidence packets."
        ),
    }
    event["event_hash"] = ledger_event_hash(event)
    result.ledger_revisions.append(event)
    return event


def apply_only_x_claim_followup(result: ControllerResult) -> list[str]:
    """Class claims and mark unmarked only_x as followup_required."""

    annotate_source_origins(result.sources)
    added: list[str] = []
    covered = {
        item.get("claim_id")
        for item in result.followups
        if isinstance(item, Mapping) and item.get("claim_id")
    }
    default_branch = result.branches[0].branch_id if result.branches else None
    by_source_id = sources_by_id(result.sources)
    for claim in result.claims:
        claim_id = str(claim.get("claim_id") or "")
        if not claim_id:
            continue
        profile = claim_evidence_profile(
            claim_id, evidence=result.evidence, sources=by_source_id
        )
        klass = verification_class_from_profile(profile)
        claim["verification_class"] = klass
        claim["discovery_origin"] = discovery_origin_from_profile(profile)
        if klass != "only_x":
            continue
        latest = next(
            (
                row
                for row in reversed(result.ledger_revisions)
                if row.get("claim_id") == claim_id
            ),
            None,
        )
        if (
            latest is not None
            and latest.get("disposition") == "reject"
            and "web" in profile.contradicting_packet_origins
        ):
            # Qualifying contradicting web evidence settled this only_x claim.
            # Own packet origin, not lineage: a web ancestor of an X/local
            # packet does not skip followup. Isolated adopt/reject without
            # that evidence also does not: only_x is not evadable by ledger
            # disposition alone.
            continue
        already = latest is not None and latest.get("disposition") == "followup_required"
        if not already:
            for packet in result.evidence:
                if packet.get("claim_id") != claim_id:
                    continue
                if packet.get("disposition") not in {"adopt", "reject"}:
                    packet["disposition"] = "followup_required"
                    if not packet.get("exact_gap"):
                        packet["exact_gap"] = ONLY_X_FOLLOWUP_GAP
            reason = "only_x claim auto-marked followup_required."
            if latest is not None:
                # In-place: a new revision with the same packets fails
                # revision_without_new_evidence on the frozen contract.
                latest["disposition"] = "followup_required"
                latest["reason"] = reason
                latest["event_hash"] = ledger_event_hash(latest)
            else:
                append_ledger_revision(result, claim_id, reason=reason)
        if claim_id not in covered:
            followup_id = _safe_id("followup", f"only-x:{claim_id}")
            owner = claim.get("owner_branch_id") or default_branch
            result.followups.append(
                {
                    "followup_id": followup_id,
                    "claim_id": claim_id,
                    "gap": ONLY_X_FOLLOWUP_GAP,
                    "exact_action": (
                        "Cite a web source verified against this X/social lead "
                        "in the same claim, or keep followup_required."
                    ),
                    "decision_change": (
                        "A web verification packet can change the disposition "
                        "of this only_x claim."
                    ),
                    "owner_branch_id": owner,
                    "state": "requested",
                    "evidence_ids": [
                        row["evidence_id"]
                        for row in result.evidence
                        if row.get("claim_id") == claim_id
                    ],
                    "source_ids": [
                        row["source_id"]
                        for row in result.evidence
                        if row.get("claim_id") == claim_id and row.get("source_id")
                    ],
                }
            )
            covered.add(claim_id)
        warning = (
            f"only_x claim {claim_id} marked followup_required "
            "(no web verification packet)."
        )
        if warning not in result.warnings:
            result.warnings.append(warning)
            added.append(warning)
    return added


class ControllerError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class ControlledCrash(RuntimeError):
    """Test-only fault injected at a named durable recovery boundary."""


@dataclass
class DynamicBranch:
    branch_id: str
    parent_branch_id: str | None
    capability: str
    objective: str
    status: str = "PENDING"
    source_ids: tuple[str, ...] = ()
    rationale: str | None = None
    why_non_substitutable: str | None = None
    root_claim_id: str | None = None
    spawned_from_source_id: str | None = None
    origin_event_id: str | None = None
    stop_reason: str | None = None
    next_possible_step: str | None = None
    idempotency_key: str = "branch-key:pending"
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)
    physical_attempts: int = 0
    proposed_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["source_ids"] = list(self.source_ids)
        value["schema_version"] = "evidence-branch.v1"
        value.pop("physical_attempts", None)
        if not value.get("proposed_by"):
            value.pop("proposed_by", None)
        return value


@dataclass
class DynamicAttempt:
    attempt_id: str
    branch_id: str
    session_id: str
    requested_model: str = REQUESTED_MODEL
    resolved_model: str | None = None
    status: str = "PLANNED"
    receipt: dict[str, Any] | None = None
    trace: dict[str, Any] | None = None
    worker_id: str | None = None
    role: str = "principal"
    topology_mode: str = "SINGLE"
    started_at: str | None = None
    finished_at: str | None = None
    tool_receipts: tuple[dict[str, Any], ...] = ()
    outcome: dict[str, Any] | None = None
    retry_of_attempt_id: str | None = None
    idempotency_key: str = "attempt-key:pending"
    profile_ref: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["tool_receipts"] = list(self.tool_receipts)
        value["schema_version"] = "branch-attempt.v1"
        return value


@dataclass
class ControllerResult:
    run_id: str
    request: dict[str, Any]
    provider_kind: str = "unresolved"
    test_mode: bool = False
    state: str = "RUNNING"
    route_mode: str = "SINGLE"
    route_reason: str = "Every run begins with one principal worker."
    selection_mode: str = "LEGACY_DYNAMIC"
    roster_sha256: str | None = None
    local_source_bundle_sha256: str | None = None
    roster_bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    branches: list[DynamicBranch] = field(default_factory=list)
    attempts: list[DynamicAttempt] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    claims: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    followups: list[dict[str, Any]] = field(default_factory=list)
    pending_input_requests: list[PendingInputRequest] = field(default_factory=list)
    input_bindings: list[ResearchInputBinding] = field(default_factory=list)
    coverage: list[dict[str, Any]] = field(default_factory=list)
    retained_artifacts: list[dict[str, Any]] = field(default_factory=list)
    source_aliases: dict[str, str] = field(default_factory=dict)
    staged_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    attempt_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    provider_receipts: list[dict[str, Any]] = field(default_factory=list)
    profile_selections: list[dict[str, Any]] = field(default_factory=list)
    ledger_revisions: list[dict[str, Any]] = field(default_factory=list)
    journal_events: list[dict[str, Any]] = field(default_factory=list)
    route_decisions: list[dict[str, Any]] = field(default_factory=list)
    executed_topology: str = "SINGLE"
    failed_branches: list[dict[str, Any]] = field(default_factory=list)
    branch_genealogy: list[dict[str, Any]] = field(default_factory=list)
    coverage_manifest: dict[str, Any] = field(default_factory=dict)
    telemetry: dict[str, Any] = field(default_factory=dict)
    summaries: list[dict[str, str]] = field(default_factory=list)
    absence_ledger: list[dict[str, Any]] = field(default_factory=list)
    search_breadth_challenges: list[dict[str, Any]] = field(default_factory=list)
    cleared_parent_links: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    error: dict[str, str] | None = None
    created_at: str = field(default_factory=_utc_now)
    completed_at: str | None = None
    prior_research_record: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "request": deepcopy(self.request),
            "provider_kind": self.provider_kind,
            "test_mode": self.test_mode,
            "state": self.state,
            "route_mode": self.route_mode,
            "route_reason": self.route_reason,
            "selection_mode": self.selection_mode,
            "roster_sha256": self.roster_sha256,
            "local_source_bundle_sha256": self.local_source_bundle_sha256,
            "roster_bindings": deepcopy(self.roster_bindings),
            "branches": [branch.to_dict() for branch in self.branches],
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "sources": deepcopy(self.sources),
            "claims": deepcopy(self.claims),
            "evidence": deepcopy(self.evidence),
            "followups": deepcopy(self.followups),
            "pending_input_requests": [
                request.to_dict() for request in self.pending_input_requests
            ],
            "input_bindings": [binding.to_dict() for binding in self.input_bindings],
            "coverage": deepcopy(self.coverage),
            "retained_artifacts": deepcopy(self.retained_artifacts),
            "source_aliases": deepcopy(self.source_aliases),
            "staged_results": deepcopy(self.staged_results),
            "attempt_outputs": deepcopy(self.attempt_outputs),
            "provider_receipts": deepcopy(self.provider_receipts),
            "profile_selections": deepcopy(self.profile_selections),
            "ledger_revisions": deepcopy(self.ledger_revisions),
            "journal_events": deepcopy(self.journal_events),
            "route_decisions": deepcopy(self.route_decisions),
            "executed_topology": self.executed_topology,
            "failed_branches": deepcopy(self.failed_branches),
            "branch_genealogy": deepcopy(self.branch_genealogy),
            "coverage_manifest": deepcopy(self.coverage_manifest),
            "telemetry": deepcopy(self.telemetry),
            "summaries": deepcopy(self.summaries),
            "absence_ledger": deepcopy(self.absence_ledger),
            "search_breadth_challenges": deepcopy(self.search_breadth_challenges),
            "cleared_parent_links": deepcopy(self.cleared_parent_links),
            "warnings": list(self.warnings),
            "stop_reason": self.stop_reason,
            "error": deepcopy(self.error),
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "prior_research_record": deepcopy(self.prior_research_record),
            "verification": deepcopy(self.verification),
        }

    def checkpoint(self) -> dict[str, Any]:
        return self.to_dict()

    @classmethod
    def from_checkpoint(cls, value: Mapping[str, Any]) -> "ControllerResult":
        payload = deepcopy(dict(value))
        payload.setdefault("selection_mode", "LEGACY_DYNAMIC")
        payload.setdefault("roster_sha256", None)
        payload.setdefault("local_source_bundle_sha256", None)
        payload.setdefault("prior_research_record", None)
        payload.setdefault("verification", None)
        payload.setdefault("roster_bindings", {})
        payload.setdefault("cleared_parent_links", [])
        branches = []
        for row in payload.get("branches", []):
            item = dict(row)
            item.pop("schema_version", None)
            branches.append(DynamicBranch(**item))
        attempts = []
        for row in payload.get("attempts", []):
            item = dict(row)
            item.pop("schema_version", None)
            item["tool_receipts"] = tuple(item.get("tool_receipts", []))
            attempts.append(DynamicAttempt(**item))
        input_requests = [
            validate_pending_input_request(row)
            for row in payload.get("pending_input_requests", [])
        ]
        input_bindings = [
            validate_research_input_binding(row)
            for row in payload.get("input_bindings", [])
        ]
        payload["branches"] = branches
        payload["attempts"] = attempts
        payload["pending_input_requests"] = input_requests
        payload["input_bindings"] = input_bindings
        payload.pop("mode_resolution", None)
        return cls(**payload)

    @classmethod
    def from_sealed_payload(cls, value: Mapping[str, Any]) -> "ControllerResult":
        """Rebuild a ControllerResult from a sealed JSON payload.

        Sealed files may carry extra keys (``schema_version``, the stamped
        contract, the report) that ``from_checkpoint`` rejects. Unknown nested
        keys on branches and attempts are dropped the same way.
        """

        payload = deepcopy(dict(value))
        payload.setdefault("selection_mode", "LEGACY_DYNAMIC")
        payload.setdefault("roster_sha256", None)
        payload.setdefault("prior_research_record", None)
        payload.setdefault("verification", None)
        payload.setdefault("roster_bindings", {})
        payload.setdefault("cleared_parent_links", [])
        branches = []
        for row in payload.get("branches") or []:
            item = _dataclass_init_kwargs(DynamicBranch, row)
            if isinstance(item.get("source_ids"), list):
                item["source_ids"] = tuple(item["source_ids"])
            branches.append(DynamicBranch(**item))
        attempts = []
        for row in payload.get("attempts") or []:
            item = _dataclass_init_kwargs(DynamicAttempt, row)
            item["tool_receipts"] = tuple(item.get("tool_receipts") or [])
            attempts.append(DynamicAttempt(**item))
        input_requests = [
            validate_pending_input_request(row)
            for row in payload.get("pending_input_requests") or []
        ]
        input_bindings = [
            validate_research_input_binding(row)
            for row in payload.get("input_bindings") or []
        ]
        payload["branches"] = branches
        payload["attempts"] = attempts
        payload["pending_input_requests"] = input_requests
        payload["input_bindings"] = input_bindings
        allowed = {item.name for item in fields(cls)}
        payload = {key: value for key, value in payload.items() if key in allowed}
        return cls(**payload)

    @property
    def contract_ready(self) -> bool:
        return bool(
            self.state == "COMPLETED"
            and self.branches
            and self.claims
            and self.sources
            and self.evidence
        )


class ResearchController:
    def __init__(
        self,
        provider: Provider,
        retention: RetentionStore | None = None,
        *,
        event_sink: Callable[..., Any] | None = None,
        checkpoint_sink: Callable[[Mapping[str, Any]], None] | None = None,
        capacity_profile: Mapping[str, Any] | None = None,
        fault_injector: Callable[[str, Mapping[str, Any]], None] | None = None,
        profile_registry: Any | None = None,
        profile_selection_sink: Callable[..., Mapping[str, Any]] | None = None,
        profile_lookup: Callable[[str, str, str], Mapping[str, Any]] | None = None,
        provider_kind: str | None = None,
        test_mode: bool | None = None,
        campaign_session_reserver: Callable[[Any], None] | None = None,
    ) -> None:
        self.provider = provider
        self.retention = retention
        self.event_sink = event_sink
        self.checkpoint_sink = checkpoint_sink
        self.max_concurrent_workers = self._capacity(capacity_profile)
        self.fault_injector = fault_injector
        self.profile_registry = profile_registry
        self.profile_selection_sink = profile_selection_sink
        self.profile_lookup = profile_lookup
        self.campaign_session_reserver = campaign_session_reserver
        inferred_kind, inferred_test_mode = self._provider_context(provider)
        self.provider_kind = provider_kind or inferred_kind
        self.test_mode = inferred_test_mode if test_mode is None else bool(test_mode)
        self._active_result: ControllerResult | None = None
        self._active_local_source_documents: tuple[Mapping[str, Any], ...] = ()
        self._active_local_source_bundle: Mapping[str, Any] | None = None
        self._active_lot_by_member: dict[str, Mapping[str, Any]] = {}

    def execute(
        self,
        request: Any,
        run_id: str,
        *,
        checkpoint: Mapping[str, Any] | None = None,
        input_bindings: tuple[Mapping[str, Any], ...] = (),
        roster: Mapping[str, Any] | None = None,
        local_source_bundle: Mapping[str, Any] | None = None,
        prior_research_record: Mapping[str, Any] | None = None,
        sealed_request: bool = False,
    ) -> ControllerResult:
        legacy = ((checkpoint is not None and "search_plan" not in (checkpoint.get("request") or {}))
                  or (sealed_request and isinstance(request, Mapping) and "search_plan" not in request))
        payload = _request_mapping(request, legacy=legacy)
        policy = payload.get("tool_policy")
        if isinstance(policy, Mapping) and policy.get("members"):
            roster_members = (
                list(roster.get("members") or [])
                if isinstance(roster, Mapping)
                else []
            )
            unknown = unknown_tool_policy_members(policy, roster_members)
            if unknown:
                raise ControllerError(
                    "TOOL_POLICY_UNKNOWN_MEMBER",
                    f"tool_policy.members names unknown member_id(s): {unknown}",
                )
        declared_local_sources = tuple(payload.get("local_sources", []))
        if declared_local_sources:
            if not isinstance(local_source_bundle, Mapping):
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_MISSING",
                    "request.local_sources has no verified host package",
                )
            rows = local_source_bundle.get("sources")
            documents = local_source_bundle.get("documents")
            if not isinstance(rows, list) or not isinstance(documents, list):
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_INVALID", "verified host package is incomplete"
                )
            packaged_declarations = tuple(str(row.get("request_path")) for row in rows)
            if packaged_declarations != declared_local_sources or len(documents) != len(rows):
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_MISMATCH",
                    "verified host package differs from request.local_sources",
                )
            local_source_documents = tuple(deepcopy(documents))
            local_source_bundle_sha256 = str(local_source_bundle.get("bundle_sha256") or "")
        else:
            if local_source_bundle is not None:
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_MISMATCH",
                    "host package exists without request.local_sources",
                )
            local_source_documents = ()
            local_source_bundle_sha256 = None
        incoming_prior = (
            dict(prior_research_record)
            if isinstance(prior_research_record, Mapping)
            else None
        )
        result = (
            ControllerResult.from_checkpoint(checkpoint)
            if checkpoint is not None
            else self._new_result(
                payload,
                run_id,
                roster=roster,
                local_source_bundle=local_source_bundle,
                prior_research_record=incoming_prior,
            )
        )
        result.request.setdefault("local_sources", [])
        from .search_plan import resolve_search_plan
        try:
            resolution = resolve_search_plan(payload, roster)
        except IntakeError as exc:
            raise ControllerError(exc.code, str(exc)) from exc
        if not legacy:
            result.telemetry.setdefault("search_plan", resolution)
        if result.run_id != run_id or result.request != payload:
            raise ControllerError("CHECKPOINT_IDENTITY_MISMATCH", run_id)
        if result.local_source_bundle_sha256 != local_source_bundle_sha256:
            raise ControllerError(
                "LOCAL_SOURCE_BUNDLE_MISMATCH",
                "checkpoint local source package binding differs from the archive",
            )
        if incoming_prior is not None:
            if result.prior_research_record is None:
                result.prior_research_record = incoming_prior
            elif result.prior_research_record != incoming_prior:
                raise ControllerError(
                    "PRIOR_RECORD_MISMATCH",
                    "checkpoint prior_research_record differs from the archive ingest",
                )
        if roster is not None and result.selection_mode == "CLIENT_SELECTED":
            validated = validate_roster(roster)
            if (
                result.roster_sha256 is not None
                and result.roster_sha256 != validated["roster_sha256"]
            ):
                raise ControllerError(
                    "ROSTER_CHECKPOINT_MISMATCH",
                    "checkpoint roster_sha256 does not match the supplied roster",
                )
        self._active_result = result
        if result.state in TERMINAL_STATES:
            self._active_result = None
            return result
        result.state = "RUNNING"
        self._register_prior_sources(result)
        self._register_prior_claims(result)
        self._apply_research_inputs(result, input_bindings)
        branch_index = {branch.branch_id: branch for branch in result.branches}
        source_index = {source["source_id"]: source for source in result.sources}
        claim_index = {claim["claim_id"]: claim for claim in result.claims}
        retained_index = {
            artifact["source_id"]: artifact for artifact in result.retained_artifacts
        }
        lot_by_member: dict[str, Mapping[str, Any]] = {}
        if (
            is_batch_mode(result.route_mode)
            and payload.get("lots")
            and result.roster_bindings
        ):
            lot_by_member = assign_lots_to_members(
                payload["lots"], list(result.roster_bindings.values())
            )
        self._active_local_source_documents = local_source_documents
        self._active_local_source_bundle = local_source_bundle
        self._active_lot_by_member = lot_by_member

        try:
            self._restore_observed_budget(result)
            halt = self._budget_halt_reason(result)
            if halt:
                result.telemetry["budget_stop_reason"] = halt
                result.telemetry["stopped_by_budget"] = halt == "USAGE_BUDGET_EXHAUSTED"
                result.stop_reason = str(halt)
                now = _utc_now()
                for attempt in result.attempts:
                    if attempt.status == "RUNNING":
                        attempt.status = "CANCELLED"
                        attempt.finished_at = now
                        attempt.outcome = {
                            "code": str(halt),
                            "message": "usage budget halted recovered in-flight work",
                        }
                for branch in result.branches:
                    if branch.status in {"LEASED", "RUNNING"}:
                        branch.status = "STOPPED"
                        branch.stop_reason = str(halt)
                        branch.updated_at = now
                result.state = "COMPLETED"
                self._checkpoint(result)
                return result
            self._recover_checkpoint(result, branch_index)
            if result.state == "BLOCKED":
                self._checkpoint(result)
                return result
            # Durable-attempt adoption can retain sources absent from the
            # checkpoint. Bind citations against that recovered inventory.
            retained_index = {
                artifact["source_id"]: artifact for artifact in result.retained_artifacts
            }
            self._merge_staged_results(
                result,
                branch_index,
                source_index,
                claim_index,
                retained_index,
            )
            self._maybe_plan_branch_proposal_wave(
                result, branch_index, source_index, retained_index
            )
            self._maybe_plan_web_followup(result, branch_index, source_index)
            self._maybe_plan_verification_wave(
                result, branch_index, source_index
            )
            self._update_route(result)
            queue = deque(
                branch.branch_id
                for branch in result.branches
                if self._branch_is_runnable(result, branch)
            )
            while queue:
                pending_ids = [
                    branch_id
                    for branch_id in queue
                    if self._branch_is_runnable(result, branch_index[branch_id])
                ]
                queue.clear()
                if not pending_ids:
                    continue
                if result.selection_mode == "CLIENT_SELECTED":
                    # Roster members are independent. Capacity 1/2/4/8 gates
                    # adaptive fan-out, not a client-owned panel.
                    wave_width = len(pending_ids)
                elif is_batch_mode(result.route_mode) or result.route_mode == "PANEL":
                    wave_width = self.max_concurrent_workers
                else:
                    wave_width = 1
                wave_ids = pending_ids[:wave_width]
                queue.extend(pending_ids[wave_width:])
                wave: list[tuple[DynamicBranch, DynamicAttempt, ProviderInvocation]] = []
                for branch_id in wave_ids:
                    branch = branch_index[branch_id]
                    attempt = self._planned_attempt(result, branch)
                    self._consume_branch_inputs(result, branch, attempt)
                    invocation = self._build_provider_invocation(
                        result, branch, attempt
                    )
                    wave.append((branch, attempt, invocation))
                    self._emit("attempt_planned", attempt.to_dict())
                # The PLANNED checkpoint proves the provider was not invoked;
                # resuming this state is therefore safe.
                self._checkpoint(result)
                self._fault(
                    "after_attempt_planned_before_invoke",
                    {"attempt_ids": [attempt.attempt_id for _, attempt, _ in wave]},
                )
                for branch, attempt, _ in wave:
                    branch.status = "RUNNING"
                    branch.updated_at = _utc_now()
                    attempt.status = "RUNNING"
                    attempt.started_at = _utc_now()
                    self._emit("attempt_started", attempt.to_dict())
                # A crash after this checkpoint is ambiguous and must reconcile
                # the trace rather than blindly repeat the call.
                self._checkpoint(result)
                outcomes = self._invoke_wave(result, wave)
                if any(
                    isinstance(outcome, ProviderError) and outcome.code == "RUN_CANCELLED"
                    for outcome in outcomes.values()
                ):
                    self._finish_operator_cancel(result, wave, outcomes)
                    return result
                provider_failures = False
                halt = result.telemetry.get("budget_stop_reason")
                if halt:
                    result.stop_reason = str(halt)
                    for branch, attempt, invocation in wave:
                        if attempt.attempt_id in outcomes:
                            continue
                        attempt.status = "CANCELLED"
                        attempt.finished_at = _utc_now()
                        attempt.outcome = {
                            "code": str(halt),
                            "message": "usage budget halted further dispatch",
                        }
                for branch, attempt, invocation in wave:
                    if attempt.attempt_id not in outcomes:
                        continue
                    outcome = outcomes[attempt.attempt_id]
                    try:
                        if isinstance(outcome, ProviderError):
                            if outcome.code == "WORKER_OUTPUT_MISSING":
                                self._fail_worker_output_missing(
                                    result, branch, attempt, outcome
                                )
                                if branch.status == "BLOCKED":
                                    provider_failures = True
                                continue
                            if self._block_provider_failure(
                                result, branch, attempt, outcome
                            ):
                                provider_failures = True
                            continue
                        self._stage_provider_result(
                            result,
                            branch,
                            attempt,
                            outcome,
                            retained_index,
                            invocation,
                        )
                        self._checkpoint(result)
                        self._fault(
                            "after_retrieval_before_merge",
                            {
                                "attempt_id": attempt.attempt_id,
                                "branch_id": branch.branch_id,
                            },
                        )
                    except CatalogError as exc:
                        if result.selection_mode != "CLIENT_SELECTED":
                            raise
                        self._block_member_checkpoint_failure(
                            result, branch, attempt, exc
                        )
                        provider_failures = True
                self._merge_staged_results(
                    result,
                    branch_index,
                    source_index,
                    claim_index,
                    retained_index,
                )
                if halt:
                    queue.clear()
                else:
                    self._maybe_plan_branch_proposal_wave(
                        result,
                        branch_index,
                        source_index,
                        retained_index,
                        wave_attempts=tuple(attempt for _, attempt, _ in wave),
                    )
                    self._maybe_plan_web_followup(result, branch_index, source_index)
                    self._maybe_plan_verification_wave(
                        result, branch_index, source_index
                    )
                    for branch in result.branches:
                        if (
                            self._branch_is_runnable(result, branch)
                            and branch.branch_id not in queue
                        ):
                            queue.append(branch.branch_id)
                self._update_route(result)
                self._checkpoint(result)
                if provider_failures:
                    if result.selection_mode == "CLIENT_SELECTED":
                        # Roster members are independent; keep draining runnable
                        # siblings so one bad lane cannot abort the panel.
                        self._checkpoint(result)
                    else:
                        result.state = "BLOCKED"
                        result.stop_reason = (
                            "One or more provider branches failed; "
                            "successful siblings were preserved."
                        )
                        self._stop_client_selected_root(result)
                        self._emit(
                            "run_blocked", {"failed_branches": result.failed_branches}
                        )
                        self._checkpoint(result)
                        break

            if result.state == "RUNNING":
                open_inputs = [
                    item
                    for item in result.pending_input_requests
                    if str(item.state) == "OPEN"
                ]
                partial_open = [
                    item
                    for item in open_inputs
                    if str(item.kind) == "PARTIAL_ROSTER"
                ]
                if partial_open or (
                    open_inputs and not self._roster_panel_finishes_with_notes(result)
                ):
                    result.state = "WAITING_FOR_INPUT"
                    result.stop_reason = (
                        "A preset roster member exhausted the empty-lens retry cap."
                        if partial_open
                        else "Provider-declared actionable gaps require bounded owner input."
                    )
                    self._stop_client_selected_root(result)
                    self._emit(
                        "run_waiting_for_input",
                        {
                            "run_id": result.run_id,
                            "request_ids": [item.request_id for item in open_inputs],
                        },
                    )
                    self._checkpoint(result)
                else:
                    requested_mode = str(result.request.get("mode", "AUTO")).upper()
                    if (
                        result.selection_mode != "CLIENT_SELECTED"
                        and requested_mode in {"BATCH", "BATCHES", "PANEL"}
                        and result.executed_topology != requested_mode
                    ):
                        raise ControllerError(
                            "EXPLICIT_ROUTE_UNSATISFIED",
                            f"{requested_mode} was requested but no compatible two-branch frontier materialized",
                        )
                    self._stop_client_selected_root(result)
                    requested_notes = sum(
                        1
                        for item in result.followups
                        if item.get("state") == "requested"
                    )
                    note_warning = None
                    if (
                        requested_notes
                        and self._roster_panel_finishes_with_notes(result)
                    ):
                        note_warning = (
                            f"{requested_notes} follow-up note(s) preserved at the "
                            f"end; the {result.executed_topology} run did not wait "
                            "for owner input."
                        )
                    if (
                        result.selection_mode == "CLIENT_SELECTED"
                        and result.failed_branches
                        and not any(
                            attempt.status == "COMPLETED" for attempt in result.attempts
                        )
                    ):
                        result.state = "BLOCKED"
                        result.stop_reason = (
                            "All CLIENT_SELECTED member attempts failed; "
                            "no successful sibling was preserved."
                        )
                        self._emit(
                            "run_blocked", {"failed_branches": result.failed_branches}
                        )
                    elif not self._block_empty_roster_delivery(result):
                        result.state = "COMPLETED"
                        self._prepare_lineage(result)
                        result.stop_reason = self._derive_stop_reason(result)
                        if result.failed_branches and result.selection_mode == "CLIENT_SELECTED":
                            if is_batch_mode(result.route_mode):
                                result.warnings.append(
                                    f"{len(result.failed_branches)} BATCHES lot(s) "
                                    "failed; successful lots were preserved and "
                                    "synthesis ran on what remained."
                                )
                            else:
                                result.warnings.append(
                                    f"{len(result.failed_branches)} CLIENT_SELECTED member(s) "
                                    "failed; successful siblings were preserved."
                                )
                        if note_warning:
                            result.warnings.append(note_warning)
                        self._emit(
                            "run_completed",
                            {"run_id": result.run_id, "stop_reason": result.stop_reason},
                        )
                    elif note_warning:
                        result.warnings.append(note_warning)
                    result.completed_at = _utc_now()
                    self._finalize_coverage(result)
                    self._finalize_verification(result)
                    self._finalize_branch_genealogy(result)
                    self._aggregate_telemetry(result)
                    self._checkpoint(result)
        except (PolicyViolation, RetentionError, ControllerError) as exc:
            result.state = "FAILED"
            result.error = {
                "code": getattr(exc, "code", type(exc).__name__),
                "message": str(exc),
            }
            result.stop_reason = "Host validation failed closed."
            result.completed_at = _utc_now()
            self._stop_client_selected_root(result)
            for branch in result.branches:
                if branch.status in {"LEASED", "RUNNING"}:
                    branch.status = "BLOCKED"
                    branch.stop_reason = str(exc)
                    branch.updated_at = result.completed_at
            # Staging may mark COMPLETED before outcome is written; never
            # checkpoint a terminal attempt missing finished_at/outcome.
            self._terminalize_incomplete_attempts(
                result,
                code=str(getattr(exc, "code", type(exc).__name__)),
                message=str(exc),
            )
            self._emit("run_failed", result.error)
            self._checkpoint(result)
        finally:
            if result.state in TERMINAL_STATES:
                result.completed_at = result.completed_at or _utc_now()
                self._finalize_coverage(result)
                self._finalize_branch_genealogy(result)
                self._aggregate_telemetry(result)
                self._checkpoint(result)
            self._active_result = None
            self._active_local_source_documents = ()
            self._active_local_source_bundle = None
            self._active_lot_by_member = {}
        return result

    run = execute

    def _apply_research_inputs(
        self,
        result: ControllerResult,
        incoming: tuple[Mapping[str, Any], ...],
    ) -> None:
        """Merge catalog bindings without allowing a replay to consume twice."""

        requests = {item.request_id: item for item in result.pending_input_requests}
        existing = {item.input_id: item for item in result.input_bindings}
        by_request = {item.request_id: item for item in result.input_bindings}
        for raw in incoming:
            try:
                binding = validate_research_input_binding(raw)
            except Exception as exc:
                raise ControllerError("RESEARCH_INPUT_BINDING_INVALID", str(exc)) from exc
            current = existing.get(binding.input_id)
            if current is not None:
                if (
                    current.request_id != binding.request_id
                    or str(current.kind) != str(binding.kind)
                    or dict(current.response) != dict(binding.response)
                ):
                    raise ControllerError(
                        "RESEARCH_INPUT_BINDING_CONFLICT", binding.input_id
                    )
                # The reconstructible checkpoint is authoritative when SQLite
                # is one monotonic lifecycle update behind it after a crash.
                if str(current.state) == "CONSUMED" and str(binding.state) == "BOUND":
                    continue
                if current != binding:
                    raise ControllerError(
                        "RESEARCH_INPUT_BINDING_CONFLICT", binding.input_id
                    )
                continue
            other = by_request.get(binding.request_id)
            if other is not None and other.input_id != binding.input_id:
                raise ControllerError(
                    "RESEARCH_INPUT_REQUEST_ALREADY_BOUND", binding.request_id
                )
            request = requests.get(binding.request_id)
            if request is None:
                raise ControllerError(
                    "RESEARCH_INPUT_REQUEST_UNKNOWN", binding.request_id
                )
            if str(request.kind) != str(binding.kind):
                raise ControllerError(
                    "RESEARCH_INPUT_KIND_MISMATCH", binding.request_id
                )
            if str(binding.state) != "BOUND":
                raise ControllerError(
                    "RESEARCH_INPUT_CHECKPOINT_MISSING",
                    "a consumed database binding must already exist in the checkpoint",
                )
            updated_request = replace(
                request,
                state=InputLifecycleState.BOUND,
                bound_input_id=binding.input_id,
                bound_at=binding.supplied_at,
            )
            result.pending_input_requests[
                result.pending_input_requests.index(request)
            ] = validate_pending_input_request(updated_request)
            requests[binding.request_id] = updated_request
            result.input_bindings.append(binding)
            existing[binding.input_id] = binding
            by_request[binding.request_id] = binding
            branch = next(
                (item for item in result.branches if item.branch_id == request.branch_id),
                None,
            )
            # Multiple OPEN followups may target the same branch; the first binding
            # flips WAITING_FOR_INPUT -> PENDING so siblings must still apply.
            if branch is None or branch.status not in {"WAITING_FOR_INPUT", "PENDING"}:
                raise ControllerError(
                    "RESEARCH_INPUT_BRANCH_STATE_INVALID", request.branch_id
                )
            if (
                str(request.kind) == "PARTIAL_ROSTER"
                and str(binding.response.get("answer") or "") == "accept_partial"
            ):
                if branch.status == "WAITING_FOR_INPUT":
                    branch.status = "BLOCKED"
                    branch.stop_reason = (
                        branch.stop_reason
                        or "Owner accepted a partial roster after the empty-lens cap."
                    )
                    branch.updated_at = _utc_now()
                    last = next(
                        (
                            item
                            for item in reversed(result.attempts)
                            if item.branch_id == branch.branch_id
                        ),
                        None,
                    )
                    code = str((last.outcome or {}).get("code") or "INITIAL_PHASE_EMPTY") if last else "INITIAL_PHASE_EMPTY"
                    if code == "REASSIGNMENT_EMPTY":
                        code = "INITIAL_PHASE_EMPTY"
                    if not any(
                        row.get("branch_id") == branch.branch_id
                        for row in result.failed_branches
                    ):
                        result.failed_branches.append(
                            {
                                "branch_id": branch.branch_id,
                                "attempt_id": last.attempt_id if last else request.attempt_id,
                                "code": code,
                                "message": branch.stop_reason,
                            }
                        )
                    now = _utc_now()
                    last_attempt_id = last.attempt_id if last else request.attempt_id
                    result.pending_input_requests[
                        result.pending_input_requests.index(updated_request)
                    ] = validate_pending_input_request(
                        replace(
                            updated_request,
                            state=InputLifecycleState.CONSUMED,
                            consumed_at=now,
                            consumed_by_attempt_id=last_attempt_id,
                        )
                    )
                    result.input_bindings[-1] = validate_research_input_binding(
                        replace(
                            binding,
                            state=InputLifecycleState.CONSUMED,
                            consumed_at=now,
                            consumed_by_attempt_id=last_attempt_id,
                        )
                    )
                    self._emit(
                        "research_input_consumed",
                        {
                            "request_id": request.request_id,
                            "input_id": binding.input_id,
                            "attempt_id": last_attempt_id,
                            "branch_id": branch.branch_id,
                        },
                    )
            elif branch.status == "WAITING_FOR_INPUT":
                branch.status = "PENDING"
                branch.stop_reason = None
                branch.next_possible_step = None
                branch.updated_at = _utc_now()
                if str(request.kind) == "PARTIAL_ROSTER":
                    misses = self._contract_retry_miss_count(result, branch.branch_id)
                    until = dict(result.telemetry.get("partial_roster_retry_until") or {})
                    until[branch.branch_id] = max(
                        misses + 1, int(until.get(branch.branch_id) or 0)
                    )
                    result.telemetry["partial_roster_retry_until"] = until
            self._emit(
                "research_input_bound",
                {
                    "request_id": request.request_id,
                    "input_id": binding.input_id,
                    "branch_id": branch.branch_id,
                },
            )

    def _consume_branch_inputs(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
    ) -> tuple[dict[str, Any], ...]:
        now = _utc_now()
        request_indexes = {
            request.request_id: index
            for index, request in enumerate(result.pending_input_requests)
            if request.branch_id == branch.branch_id and str(request.state) == "BOUND"
        }
        consumed: list[dict[str, Any]] = []
        for index, binding in enumerate(list(result.input_bindings)):
            if binding.request_id not in request_indexes or str(binding.state) != "BOUND":
                continue
            updated_binding = validate_research_input_binding(
                replace(
                    binding,
                    state=InputLifecycleState.CONSUMED,
                    consumed_at=now,
                    consumed_by_attempt_id=attempt.attempt_id,
                )
            )
            result.input_bindings[index] = updated_binding
            request_index = request_indexes[binding.request_id]
            request = result.pending_input_requests[request_index]
            result.pending_input_requests[request_index] = validate_pending_input_request(
                replace(
                    request,
                    state=InputLifecycleState.CONSUMED,
                    consumed_at=now,
                    consumed_by_attempt_id=attempt.attempt_id,
                )
            )
            for followup in result.followups:
                if followup.get("followup_id") == request.followup_id:
                    followup["state"] = "resolved"
            attempt.retry_of_attempt_id = attempt.retry_of_attempt_id or request.attempt_id
            consumed.append(updated_binding.to_dict())
            self._emit(
                "research_input_consumed",
                {
                    "request_id": request.request_id,
                    "input_id": binding.input_id,
                    "attempt_id": attempt.attempt_id,
                    "branch_id": branch.branch_id,
                },
            )
        return tuple(consumed)

    @staticmethod
    def _capacity(profile: Mapping[str, Any] | None) -> int:
        if profile is None:
            return 1
        status = str(profile.get("status", "uncalibrated"))
        if status.casefold() == "uncalibrated":
            return 1
        if status != "CALIBRATED":
            raise ControllerError(
                "CAPACITY_PROFILE_INVALID", "parallelism requires a CALIBRATED profile"
            )
        value = profile.get("chosen_max_concurrency", profile.get("max_concurrent_workers"))
        if value not in {1, 2, 4, 8}:
            raise ControllerError(
                "CAPACITY_PROFILE_INVALID", "max_concurrent_workers must be 1, 2, 4, or 8"
            )
        return int(value)

    def _recover_checkpoint(
        self,
        result: ControllerResult,
        branch_index: Mapping[str, DynamicBranch],
    ) -> None:
        for attempt in result.attempts:
            branch = branch_index[attempt.branch_id]
            if attempt.status == "COMPLETED" and attempt.attempt_id in result.staged_results:
                branch.status = "RUNNING"
            elif attempt.status == "PLANNED":
                if branch.status != "RUNNING":
                    branch.status = "LEASED"
            elif attempt.status == "RUNNING":
                if self._adopt_durable_disk_attempt(result, branch, attempt):
                    continue
                receipt = self.provider.reconcile(
                    attempt.session_id, trace_dir=self._trace_dir()
                )
                if receipt is not None:
                    attempt.resolved_model = receipt.resolved_model
                    attempt.receipt = receipt.to_dict()
                    attempt.status = "AMBIGUOUS"
                    result.provider_receipts.append(receipt.to_dict())
                else:
                    attempt.status = "AMBIGUOUS"
                attempt.finished_at = _utc_now()
                attempt.outcome = {
                    "code": "AMBIGUOUS_PROVIDER_ATTEMPT",
                    "message": "Trace reconciliation did not yield a durable structured result.",
                }
                branch.status = "BLOCKED"
                branch.stop_reason = "Ambiguous provider work requires explicit follow-up."
                branch.next_possible_step = (
                    "Inspect the preassigned provider session and explicitly resume after reconciliation."
                )
                branch.updated_at = attempt.finished_at
                result.state = "BLOCKED"
                result.error = {
                    "code": "AMBIGUOUS_PROVIDER_ATTEMPT",
                    "message": (
                        "A RUNNING provider attempt lacks a durable structured output; "
                        "automatic retry is forbidden even when a trace can be reconciled."
                    ),
                }
                result.stop_reason = branch.stop_reason
                self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
                self._emit("run_blocked", result.error)
                return

    def _adopt_durable_disk_attempt(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
    ) -> bool:
        """Stage a RUNNING attempt whose stdout/terminal/receipt already exist.

        Returns True only after the attempt is terminal from archive bytes.
        Failures leave the attempt RUNNING so the caller can keep the
        AMBIGUOUS block. Never calls the provider.
        """

        if self.retention is None:
            return False
        loaded = load_durable_completed_attempt(
            archive_root=self.retention.root,
            run_id=result.run_id,
            attempt_id=attempt.attempt_id,
            session_id=attempt.session_id,
            resource_envelope=getattr(self.provider, "resource_envelope", None),
        )
        if loaded is None:
            return False
        snapshot = {
            "status": attempt.status,
            "receipt": deepcopy(attempt.receipt),
            "outcome": deepcopy(attempt.outcome),
            "finished_at": attempt.finished_at,
            "resolved_model": attempt.resolved_model,
            "trace": deepcopy(attempt.trace),
            "tool_receipts": attempt.tool_receipts,
            "provider_receipts": deepcopy(result.provider_receipts),
            "staged": deepcopy(result.staged_results.get(attempt.attempt_id)),
            "attempt_output": deepcopy(result.attempt_outputs.get(attempt.attempt_id)),
            "retained": deepcopy(result.retained_artifacts),
            "counted": list(result.telemetry.get("budget_counted_attempt_ids") or []),
            "observed": result.telemetry.get("budget_observed_tokens"),
            "failed_branches": deepcopy(result.failed_branches),
            "error": deepcopy(result.error),
            "journal": deepcopy(result.journal_events),
        }
        retained_index = {
            str(artifact["source_id"]): artifact
            for artifact in result.retained_artifacts
            if isinstance(artifact, Mapping) and artifact.get("source_id")
        }
        try:
            self._stage_provider_result(
                result, branch, attempt, loaded, retained_index
            )
            self._note_retrieved_usage(
                result, loaded, attempt_id=attempt.attempt_id
            )
        except (ControllerError, ProviderError, RetentionError):
            attempt.status = snapshot["status"]
            attempt.receipt = snapshot["receipt"]
            attempt.outcome = snapshot["outcome"]
            attempt.finished_at = snapshot["finished_at"]
            attempt.resolved_model = snapshot["resolved_model"]
            attempt.trace = snapshot["trace"]
            attempt.tool_receipts = snapshot["tool_receipts"]
            result.provider_receipts[:] = snapshot["provider_receipts"]
            result.retained_artifacts[:] = snapshot["retained"]
            result.failed_branches[:] = snapshot["failed_branches"]
            result.journal_events[:] = snapshot["journal"]
            result.error = snapshot["error"]
            if snapshot["staged"] is None:
                result.staged_results.pop(attempt.attempt_id, None)
            else:
                result.staged_results[attempt.attempt_id] = snapshot["staged"]
            if snapshot["attempt_output"] is None:
                result.attempt_outputs.pop(attempt.attempt_id, None)
            else:
                result.attempt_outputs[attempt.attempt_id] = snapshot["attempt_output"]
            result.telemetry["budget_counted_attempt_ids"] = snapshot["counted"]
            if snapshot["observed"] is None:
                result.telemetry.pop("budget_observed_tokens", None)
            else:
                result.telemetry["budget_observed_tokens"] = snapshot["observed"]
            return False
        if attempt.status not in {"COMPLETED", "FAILED"}:
            return False
        if branch.status != "BLOCKED":
            branch.status = "RUNNING"
        return True

    def _planned_attempt(
        self, result: ControllerResult, branch: DynamicBranch
    ) -> DynamicAttempt:
        existing = next(
            (
                attempt
                for attempt in result.attempts
                if attempt.branch_id == branch.branch_id and attempt.status == "PLANNED"
            ),
            None,
        )
        return existing or self._new_attempt(result, branch)

    def _contract_retry_code_for(
        self, result: ControllerResult, attempt: DynamicAttempt
    ) -> str | None:
        if not attempt.retry_of_attempt_id:
            return None
        previous = next(
            (
                item
                for item in result.attempts
                if item.attempt_id == attempt.retry_of_attempt_id
            ),
            None,
        )
        if previous is None:
            return None
        code = (previous.outcome or {}).get("code")
        if code in CONTRACT_RETRY_CODES:
            return str(code)
        # Intra-wave retry is planned before `_fail_initial_phase_empty`
        # writes the outcome; the classifier already decided the code.
        if previous.status in {"RUNNING", "PLANNED"}:
            return str(code) if code in EMPTY_LENS_RETRY_CODES else "INITIAL_PHASE_EMPTY"
        return None

    def _build_provider_invocation(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
    ) -> ProviderInvocation:
        payload = result.request
        purpose = phase_purpose(branch.branch_id)
        host_batch = ((result.telemetry.get("web_followup") or {}).get("branches") or {}).get(branch.branch_id) or {}
        infrastructure_retry = bool(
            attempt.retry_of_attempt_id
            and (result.telemetry.get("mcp_infrastructure_retries") or {}).get(self._retry_scope_key(result, branch))
            == attempt.retry_of_attempt_id
            and any(previous.attempt_id == attempt.retry_of_attempt_id
                    and (previous.outcome or {}).get("code") in MCP_INFRA_RETRY_CODES
                    for previous in result.attempts)
        )
        profile_selection = self._profile_selection_for_attempt(result, attempt)
        assigned_docs = self._active_local_source_documents
        assigned_urls: tuple[str, ...] = ()
        tool_contract = None
        failed_branches: tuple[Mapping[str, Any], ...] = ()
        partition_shape: Mapping[str, Any] | None = None
        known_sources = tuple(result.sources)
        known_claims = tuple(result.claims)
        current_dispositions = tuple(self._latest_dispositions(result))
        local_source_bundle = self._active_local_source_bundle
        lot_by_member = self._active_lot_by_member
        if is_batch_mode(result.route_mode):
            member = result.roster_bindings.get(branch.branch_id)
            if branch.branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
                assigned_docs = ()
                assigned_urls = ()
                tool_contract = TOOL_CONTRACT_NONE
                failed_branches = tuple(result.failed_branches)
            elif member is not None:
                lot = lot_by_member.get(str(member.get("member_id")))
                assigned_docs = (
                    documents_for_lot(lot, local_source_bundle or {})
                    if lot is not None
                    else ()
                )
                assigned_urls = seed_urls_for_lot(lot) if lot is not None else ()
                tool_contract = (
                    TOOL_CONTRACT_ASSIGNED if assigned_urls else TOOL_CONTRACT_NONE
                )
                # Lot workers differ only by their lot. Sibling
                # conclusions on a retry would be an instruction channel.
                known_claims = ()
                current_dispositions = ()
                if lot is not None:
                    run_source_count = len(
                        (local_source_bundle or {}).get("sources") or []
                    )
                    partition_shape = build_partition_shape(
                        lot=lot,
                        lots=tuple(payload.get("lots") or ()),
                        assigned_source_count=len(assigned_docs),
                        run_source_count=run_source_count,
                    )
                    assigned_ids = {
                        str(item.get("source_id")) for item in assigned_docs
                    }
                    known_sources = tuple(
                        source
                        for source in result.sources
                        if str(source.get("source_id")) in assigned_ids
                    )
        elif retrieval_intent(payload) == RETRIEVAL_NONE:
            # Offline is declared, never inferred from attachments: adding
            # context to a research question must not remove discovery. The
            # attachment inference survives only inside BATCHES above, where a
            # lot without seed URLs is the documented offline unit (issue #124).
            tool_contract = TOOL_CONTRACT_NONE
        member_binding = result.roster_bindings.get(branch.branch_id)
        member_id = None
        if isinstance(member_binding, Mapping) and member_binding.get("member_id"):
            member_id = str(member_binding["member_id"])
        resolved_contract = (
            tool_contract if tool_contract is not None else TOOL_CONTRACT_WEB
        )
        if member_id is None and branch.parent_branch_id:
            inherited = result.roster_bindings.get(branch.parent_branch_id) or {}
            member_id = str(inherited.get("member_id") or "") or None
        policy = payload.get("tool_policy") if isinstance(payload.get("tool_policy"), Mapping) else None
        allowed = resolve_allowed_native_tools(
            resolved_contract, policy, member_id=member_id
        )
        if purpose == "web_followup":
            allowed = frozenset(allowed if allowed is not None else WEB_TOOLS) & {"WebSearch", "WebFetch"}
        from .search_plan import member_plan
        # Proposal children retain the bound roster member; phase-only workers
        # never acquire a discovery obligation from the run default.
        plan = member_plan(payload, member_id=member_id, tool_contract=resolved_contract,
            allowed=sorted(allowed) if allowed is not None else None,
            phase=purpose)
        retry_instruction = (
            branch.next_possible_step if attempt.retry_of_attempt_id else None
        )
        seeded_source_urls: tuple[str, ...] = ()
        if attempt.retry_of_attempt_id:
            stored = (result.telemetry.get("empty_retry_seed_urls") or {}).get(
                branch.branch_id
            ) or []
            seeded_source_urls = tuple(
                str(url) for url in stored if isinstance(url, str) and url
            )
            # Sibling claims land in the ledger at merge, after the miss that
            # queued this retry. Resolve the URLs here, once that merge exists.
            if not seeded_source_urls and str(retry_instruction or "").startswith(
                "Reassigned mission:"
            ):
                noted = result.telemetry.get("lost_member_reassigned_to") or {}
                sibling = (
                    noted.get("reassigned_to")
                    if isinstance(noted, Mapping)
                    and noted.get("branch_id") == branch.branch_id
                    else None
                )
                if isinstance(sibling, str) and sibling:
                    seeded_source_urls = tuple(
                        self._sibling_source_urls(result, sibling)
                    )
                    if seeded_source_urls:
                        self._remember_seed_urls(
                            result, branch.branch_id, seeded_source_urls
                        )
        if str(retry_instruction or "").startswith("Reassigned mission:"):
            borrowed = self._sibling_method_for_reassignment(result, branch.branch_id)
            if borrowed is not None:
                method, sha = borrowed
                # The attempt stays on the lost branch, so the method's
                # capability has to name that branch. The mission and the
                # checklist are the sibling's: the plan-only method stays off
                # this prompt.
                adapted = dict(method)
                adapted["capability"] = str(branch.capability)
                profile_selection = {
                    "specialist_method": adapted,
                    "profile_ref": {"content_sha256": sha},
                }
        return ProviderInvocation(
            run_id=result.run_id,
            attempt_id=attempt.attempt_id,
            session_id=attempt.session_id,
            branch=branch.to_dict(),
            request=payload,
            known_sources=known_sources,
            known_claims=known_claims,
            known_evidence=tuple(result.evidence),
            resolved_search_plan=plan,
            member_id=member_id,
            phase_purpose=purpose,
            target_claim_text_sha256={cid: (result.telemetry["web_followup"]["targets"][cid]["text_sha256"])
                                     for cid in host_batch.get("claim_ids", [])},
            current_dispositions=current_dispositions,
            research_inputs=tuple(
                binding.to_dict()
                for binding in result.input_bindings
                if binding.consumed_by_attempt_id == attempt.attempt_id
            ),
            local_source_documents=assigned_docs,
            assigned_urls=assigned_urls,
            **(
                {"allowed_native_tools": tuple(sorted(allowed))}
                if allowed is not None
                else {}
            ),
            failed_branches=failed_branches,
            partition_shape=partition_shape,
            **({"tool_contract": tool_contract} if tool_contract is not None else {}),
            specialist_method=(
                profile_selection["specialist_method"]
                if profile_selection is not None
                else None
            ),
            specialist_method_sha256=(
                profile_selection["profile_ref"]["content_sha256"]
                if profile_selection is not None
                else None
            ),
            trace_dir=self._trace_dir(),
            resume=any(
                previous.session_id == attempt.session_id
                and previous.attempt_id != attempt.attempt_id
                for previous in result.attempts
            ),
            incomplete_retry=bool(attempt.retry_of_attempt_id) and not infrastructure_retry,
            contract_retry_code=None if infrastructure_retry else self._contract_retry_code_for(result, attempt),
            retry_instruction=None if infrastructure_retry else retry_instruction,
            prior_research_record=result.prior_research_record,
            seeded_source_urls=seeded_source_urls,
            empty_end_turn_resume=not infrastructure_retry and self._prior_attempt_is_empty_end_turn(
                result, attempt
            ),
        )

    def _maybe_plan_intra_wave_retry(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        completed: DynamicAttempt,
        outcome: ProviderResult | ProviderError,
        invocation: ProviderInvocation,
        *,
        in_flight: int,
    ) -> tuple[DynamicBranch, DynamicAttempt, ProviderInvocation] | None:
        """Plan a contract retry as soon as this attempt's worker returns.

        Called from the main thread while sibling futures still run. The
        PLANNED checkpoint still proves the retry has not been invoked:
        workers only call `provider.invoke` and do not touch `result`.
        """

        if isinstance(outcome, ProviderError) and outcome.code in MCP_FAILURE_CODES:
            return self._maybe_plan_mcp_retry(
                result, branch, completed, outcome, invocation, in_flight=in_flight,
            )
        if isinstance(outcome, ProviderError):
            if outcome.code != "WORKER_OUTPUT_MISSING":
                return None
            retry_step = EMPTY_LENS_RETRY_INSTRUCTION
            if (completed.outcome or {}).get("code") != "WORKER_OUTPUT_MISSING":
                completed.outcome = {
                    "staged": False,
                    "code": "WORKER_OUTPUT_MISSING",
                    "message": outcome.message,
                }
        else:
            classified = initial_phase_empty_retry_step(
                outcome.output.to_dict(),
                outcome.receipt,
                assigned_local_documents=bool(invocation.local_source_documents),
            )
            if classified is None:
                return None
            # A reassigned attempt is the last strategy for a tool-using empty.
            # Another empty plan does not open a copy after it. Issue #184.
            if str(invocation.retry_instruction or "").startswith("Reassigned mission:"):
                return None
            if _tool_receipt_rows(outcome.receipt):
                retry_step = self._assigned_off_lot_retry_step(
                    result, branch, outcome.receipt
                )
                if retry_step is None:
                    retry_step = EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION
                    self._remember_seed_urls(
                        result,
                        branch.branch_id,
                        _result_urls_from_receipt(outcome.receipt),
                    )
            else:
                retry_step = self._empty_lens_strategy_step(
                    result, branch, outcome.receipt
                )
        if (
            result.selection_mode != "CLIENT_SELECTED"
            and in_flight >= self.max_concurrent_workers
        ):
            return None
        if not self._empty_retry_applies(result, branch):
            return None
        if any(
            existing.retry_of_attempt_id == completed.attempt_id
            for existing in result.attempts
        ):
            return None
        if any(
            existing.branch_id == branch.branch_id
            and existing.attempt_id != completed.attempt_id
            and existing.status in {"PLANNED", "RUNNING"}
            for existing in result.attempts
        ):
            return None
        contract_failures = self._contract_retry_miss_count(result, branch.branch_id)
        shown_attempts = sum(
            1 for item in result.attempts if item.branch_id == branch.branch_id
            and (item.outcome or {}).get("code") not in MCP_INFRA_RETRY_CODES
        )
        # Recorded misses lag this wave: the attempt that just returned is
        # not staged yet. Count attempts already opened so the fifth slot
        # is planned only by `_fail_initial_phase_empty` (reassign or resume).
        if (
            contract_failures >= self._empty_lens_cap(result, branch.branch_id) - 1
            or shown_attempts >= self._empty_lens_cap(result, branch.branch_id) - 1
        ):
            return None
        branch.next_possible_step = retry_step
        branch.stop_reason = None
        if completed.receipt is None and not isinstance(outcome, ProviderError):
            completed.receipt = outcome.receipt.to_dict()
            completed.tool_receipts = tuple(deepcopy(outcome.receipt.tool_receipts))
        attempt = self._new_attempt(
            result,
            branch,
            retry_of_attempt_id=completed.attempt_id,
            resume_prior_session=True,
        )
        self._consume_branch_inputs(result, branch, attempt)
        retry_invocation = self._build_provider_invocation(result, branch, attempt)
        self._emit("attempt_planned", attempt.to_dict())
        self._checkpoint(result)
        self._fault(
            "after_attempt_planned_before_invoke",
            {"attempt_ids": [attempt.attempt_id]},
        )
        branch.status = "RUNNING"
        branch.updated_at = _utc_now()
        attempt.status = "RUNNING"
        attempt.started_at = _utc_now()
        self._emit("attempt_started", attempt.to_dict())
        return (branch, attempt, retry_invocation)

    def _mcp_outcome(
        self, outcome: ProviderResult | ProviderError, invocation: ProviderInvocation,
    ) -> ProviderResult | ProviderError:
        """Apply the existing empty predicate only after the native audit."""
        if isinstance(outcome, ProviderError):
            return outcome
        receipt = outcome.receipt
        if receipt.mcp_readiness is None or _tool_receipt_rows(receipt):
            return outcome
        if initial_phase_empty_retry_step(
            outcome.output.to_dict(), receipt,
            assigned_local_documents=bool(invocation.local_source_documents),
        ) is None:
            return outcome
        audit = receipt.mcp_history_audit or {}
        state = audit.get("state")
        if state == "clear":
            return outcome
        code = "MCP_CONNECTING_DURING_ATTEMPT" if state == "connecting" else "MCP_HISTORY_UNVERIFIED"
        return ProviderError(
            code, "Empty attempt has a native MCP connecting reminder" if state == "connecting"
            else "Empty attempt has no auditable native MCP history; cause is unknown",
            details={"mcp_readiness": receipt.mcp_readiness, "mcp_history_audit": audit,
                     "receipt": receipt.to_dict(), "total_tokens": receipt.total_tokens,
                     "usage_missing_reason": receipt.usage_missing_reason},
        )

    def _maybe_plan_mcp_retry(
        self, result: ControllerResult, branch: DynamicBranch, completed: DynamicAttempt,
        outcome: ProviderError, invocation: ProviderInvocation, *, in_flight: int,
    ) -> tuple[DynamicBranch, DynamicAttempt, ProviderInvocation] | None:
        """A single shared infrastructure allowance, outside the empty ladder."""
        details = outcome.details or {}
        code = outcome.code
        if code not in MCP_INFRA_RETRY_CODES or outcome.ambiguous:
            return None
        report = details.get("mcp_readiness")
        before_prompt = code == "MCP_READY_TIMEOUT"
        envelope = ({"type": "error", "message": code, "mcpReadiness": report}
                    if before_prompt else {"sessionId": invocation.session_id,
                        "stopReason": "end_turn", "mcpReadiness": report})
        if validate_mcp_readiness(
            [envelope], session_id=invocation.session_id,
            expected_servers=(PAPER_SEARCH_MCP_SERVER_NAME,), require_error=before_prompt,
        ) is None:
            return None
        if not before_prompt:
            audit = details.get("mcp_history_audit")
            if (not isinstance(audit, Mapping) or audit.get("schema_version") != "mcp-history-audit.v1"
                or audit.get("state") != "connecting" or audit.get("session_id") != invocation.session_id
                or audit.get("prompt_id") != report.get("promptId")
                or not audit.get("history_lines") or not audit.get("event_lines")):
                return None
        used = result.telemetry.setdefault("mcp_infrastructure_retries", {})
        retry_scope = self._retry_scope_key(result, branch)
        if retry_scope in used or self._budget_halt_reason(result):
            return None
        if (result.selection_mode != "CLIENT_SELECTED" and in_flight >= self.max_concurrent_workers):
            return None
        if any(item.retry_of_attempt_id == completed.attempt_id or (
            item.branch_id == branch.branch_id and item.attempt_id != completed.attempt_id
            and item.status in {"PLANNED", "RUNNING"}
        ) for item in result.attempts):
            return None
        # Seal the failure and its actual usage before persisting a new plan.
        completed.status = "FAILED"
        completed.finished_at = _utc_now()
        completed.outcome = {"code": code, "message": outcome.message, "ambiguous": False,
                             "details": deepcopy(details)}
        if isinstance(details.get("receipt"), Mapping):
            completed.receipt = deepcopy(dict(details["receipt"]))
        used[retry_scope] = completed.attempt_id
        branch.next_possible_step = None
        branch.stop_reason = None
        attempt = self._new_attempt(result, branch, retry_of_attempt_id=completed.attempt_id,
                                    resume_prior_session=True)
        # Even a pre-prompt failure may already have created this native session.
        attempt.session_id = invocation.session_id
        self._consume_branch_inputs(result, branch, attempt)
        rebound = self._build_provider_invocation(result, branch, attempt)
        retry = replace(
            invocation, attempt_id=attempt.attempt_id, research_inputs=rebound.research_inputs,
            resume=True, incomplete_retry=False, contract_retry_code=None,
            retry_instruction=None, empty_end_turn_resume=False,
        )
        self._emit("attempt_planned", attempt.to_dict())
        self._checkpoint(result)
        self._fault("after_attempt_planned_before_invoke", {"attempt_ids": [attempt.attempt_id]})
        branch.status = "RUNNING"
        branch.updated_at = _utc_now()
        attempt.status = "RUNNING"
        attempt.started_at = _utc_now()
        self._emit("attempt_started", attempt.to_dict())
        return branch, attempt, retry

    def _usage_ceiling(self, result: ControllerResult) -> int | None:
        budget = result.request.get("usage_budget")
        if not isinstance(budget, Mapping):
            return None
        raw = budget.get("max_total_tokens")
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            return None
        return raw

    def _receipt_total_tokens(self, outcome: ProviderResult | ProviderError) -> int | None:
        if isinstance(outcome, ProviderError):
            details = outcome.details if isinstance(outcome.details, Mapping) else {}
            raw = details.get("total_tokens")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
                return raw
            return None
        receipt = getattr(outcome, "receipt", None)
        raw = getattr(receipt, "total_tokens", None)
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
        if isinstance(receipt, Mapping):
            value = receipt.get("total_tokens")
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    def _receipt_usage_missing_reason(
        self, outcome: ProviderResult | ProviderError
    ) -> str | None:
        if isinstance(outcome, ProviderError):
            details = outcome.details if isinstance(outcome.details, Mapping) else {}
            reason = details.get("usage_missing_reason")
            return str(reason) if reason else None
        receipt = getattr(outcome, "receipt", None)
        reason = getattr(receipt, "usage_missing_reason", None)
        if reason:
            return str(reason)
        if isinstance(receipt, Mapping):
            raw = receipt.get("usage_missing_reason")
            return str(raw) if raw else None
        return None

    def _note_retrieved_usage(
        self,
        result: ControllerResult,
        outcome: ProviderResult | ProviderError,
        *,
        attempt_id: str | None = None,
    ) -> None:
        counted = result.telemetry.setdefault("budget_counted_attempt_ids", [])
        if attempt_id and attempt_id in counted:
            return
        tokens = self._receipt_total_tokens(outcome)
        observed = result.telemetry.setdefault("budget_observed_tokens", 0)
        if tokens is None:
            reason = self._receipt_usage_missing_reason(outcome)
            # Scripted tests have no CLI meter. That gap is not "0 used" and
            # is not an unobserved live receipt that should halt the run.
            if reason and reason != (
                "Scripted provider has no authoritative token or cost telemetry."
            ):
                result.telemetry["budget_usage_missing"] = True
            if attempt_id:
                counted.append(attempt_id)
            return
        result.telemetry["budget_observed_tokens"] = int(observed) + int(tokens)
        if attempt_id:
            counted.append(attempt_id)

    def _restore_observed_budget(self, result: ControllerResult) -> None:
        """Re-apply tokens from checkpointed receipts without double-counting."""

        counted = result.telemetry.setdefault("budget_counted_attempt_ids", [])
        observed = int(result.telemetry.get("budget_observed_tokens") or 0)
        for attempt in result.attempts:
            if attempt.attempt_id in counted:
                continue
            receipt = attempt.receipt
            if not isinstance(receipt, Mapping):
                continue
            raw = receipt.get("total_tokens")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
                observed += raw
                counted.append(attempt.attempt_id)
        result.telemetry["budget_observed_tokens"] = observed
        result.telemetry["budget_counted_attempt_ids"] = counted

    def _budget_halt_reason(self, result: ControllerResult) -> str | None:
        ceiling = self._usage_ceiling(result)
        if ceiling is None:
            return None
        if result.telemetry.get("budget_usage_missing"):
            return "USAGE_UNOBSERVED"
        observed = int(result.telemetry.get("budget_observed_tokens") or 0)
        if observed >= ceiling:
            return "USAGE_BUDGET_EXHAUSTED"
        return None

    def _invoke_wave(
        self,
        result: ControllerResult,
        wave: list[tuple[DynamicBranch, DynamicAttempt, ProviderInvocation]],
    ) -> dict[str, ProviderResult | ProviderError]:
        outcomes: dict[str, ProviderResult | ProviderError] = {}
        if not wave:
            return outcomes
        # CLIENT_SELECTED keeps requested parallelism. Cutoff cancels futures
        # that have not started and blocks retries; in-flight work may overshoot.
        if result.selection_mode == "CLIENT_SELECTED":
            max_workers = max(len(wave) * 2, 1)
        else:
            max_workers = max(len(wave), 1)
        dispatch_cap = max_workers
        item_by_attempt = {
            attempt.attempt_id: (branch, attempt, invocation)
            for branch, attempt, invocation in wave
        }
        unsubmitted = deque(wave)
        with ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="research-wave"
        ) as pool:
            futures: dict[Future[ProviderResult], str] = {}

            def submit(
                item: tuple[DynamicBranch, DynamicAttempt, ProviderInvocation],
            ) -> Future[ProviderResult]:
                _branch, attempt, invocation = item
                if invocation.phase_purpose == "web_followup":
                    from .provider import MAX_WORKER_PROMPT_BYTES, _build_prompt
                    prompt_bytes = len(_build_prompt(invocation).encode("utf-8"))
                    if prompt_bytes > MAX_WORKER_PROMPT_BYTES:
                        batch = result.telemetry["web_followup"]["branches"][_branch.branch_id]
                        batch.setdefault("dispatch_rejected_attempt_ids", []).append(attempt.attempt_id)
                        future = Future()
                        future.set_exception(ProviderError("PROMPT_EXCEEDS_PROVIDER_BUDGET",
                            "Host target closure exceeds the real prompt byte limit before dispatch.",
                            details={"prompt_bytes": prompt_bytes, "limit_bytes": MAX_WORKER_PROMPT_BYTES,
                                     "total_tokens": 0}))
                        futures[future] = attempt.attempt_id
                        return future
                if self.campaign_session_reserver is not None:
                    self.campaign_session_reserver(invocation)
                future = pool.submit(self.provider.invoke, invocation)
                futures[future] = attempt.attempt_id
                return future

            pending: set[Future[ProviderResult]] = set()

            def fill() -> None:
                while unsubmitted and len(pending) < dispatch_cap:
                    if self._budget_halt_reason(result):
                        unsubmitted.clear()
                        return
                    item = unsubmitted.popleft()
                    pending.add(submit(item))

            fill()
            # wait(FIRST_COMPLETED) is as_completed over a set that grows when
            # a contract retry is submitted mid-wave. as_completed(original)
            # would freeze the first list and miss the retry future.
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    attempt_id = futures[future]
                    try:
                        outcomes[attempt_id] = future.result()
                    except ProviderError as exc:
                        outcomes[attempt_id] = exc
                    except Exception as exc:
                        outcomes[attempt_id] = ProviderError(
                            "PROVIDER_INVOCATION_FAILED", str(exc), ambiguous=True
                        )
                    branch, attempt, invocation = item_by_attempt[attempt_id]
                    outcomes[attempt_id] = self._mcp_outcome(outcomes[attempt_id], invocation)
                    if isinstance(outcomes[attempt_id], ProviderError):
                        self._retain_provider_failure_receipt(result, attempt, outcomes[attempt_id])
                    self._note_retrieved_usage(
                        result, outcomes[attempt_id], attempt_id=attempt_id
                    )
                    if (
                        isinstance(outcomes[attempt_id], ProviderError)
                        and outcomes[attempt_id].code == "RUN_CANCELLED"
                    ):
                        unsubmitted.clear()
                        continue
                    halt = self._budget_halt_reason(result)
                    if halt:
                        result.telemetry["budget_stop_reason"] = halt
                        unsubmitted.clear()
                        pending = {fut for fut in pending if not fut.cancel()}
                        continue
                    branch, attempt, invocation = item_by_attempt[attempt_id]
                    retry_item = self._maybe_plan_intra_wave_retry(
                        result,
                        branch,
                        attempt,
                        outcomes[attempt_id],
                        invocation,
                        in_flight=len(pending),
                    )
                    if retry_item is None:
                        continue
                    wave.append(retry_item)
                    retry_attempt = retry_item[1]
                    item_by_attempt[retry_attempt.attempt_id] = retry_item
                    unsubmitted.append(retry_item)
                fill()
        halt = self._budget_halt_reason(result)
        if halt:
            result.telemetry["budget_stop_reason"] = halt
            result.telemetry["stopped_by_budget"] = halt == "USAGE_BUDGET_EXHAUSTED"
        return outcomes

    def _keep_partial_trace_sources(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        receipts: tuple[Mapping[str, Any], ...],
    ) -> None:
        """Keep URLs a cancelled session already retrieved.

        The worker never emitted structured output. The trace still names
        the pages. They stay observed leads, not retrieved artifacts.
        """

        known = {
            str(row.get("url"))
            for row in result.sources
            if isinstance(row, Mapping) and row.get("url")
        }
        for receipt in receipts:
            urls = receipt.get("result_urls")
            if not isinstance(urls, list):
                continue
            call_id = str(receipt.get("call_id") or "call")
            for url in urls:
                if not isinstance(url, str) or not (
                    url.startswith("http://") or url.startswith("https://")
                ):
                    continue
                canonical = canonical_url(url)
                if canonical in known:
                    continue
                known.add(canonical)
                source_id = _safe_id("source", f"partial:{call_id}:{canonical}")
                result.sources.append(
                    {
                        "source_id": source_id,
                        "parent_source_id": None,
                        "discovered_via": None,
                        "kind": "signal" if is_social_url(canonical) else "lead",
                        "url": canonical,
                        "title": "Retrieved before structured output failed",
                        "publisher": "",
                        "authority": (
                            "social_self_report" if is_social_url(canonical) else "none"
                        ),
                        "scope": (
                            "about_the_post"
                            if is_social_url(canonical)
                            else "about_source_content"
                        ),
                        "observed_at": _utc_now(),
                        "access_state": "observed",
                        "artifact_ref": None,
                        "exact_gap": (
                            "The session retrieved this URL and then failed "
                            "to emit structured output."
                        ),
                        "branch_id": branch.branch_id,
                        "origin_event_id": None,
                        "declared_audit_source": False,
                        "declaration_kind": "provider_trace",
                        "discovered_by": [],
                    }
                )

    def _finish_operator_cancel(
        self,
        result: ControllerResult,
        wave: list[tuple[DynamicBranch, DynamicAttempt, ProviderInvocation]],
        outcomes: Mapping[str, ProviderResult | ProviderError],
    ) -> None:
        """Record cut attempts and stop the run. Do not start further work."""

        now = _utc_now()
        for branch, attempt, _invocation in wave:
            outcome = outcomes.get(attempt.attempt_id)
            if isinstance(outcome, ProviderError) and outcome.code == "RUN_CANCELLED":
                self._mark_operator_cancelled(result, branch, attempt, outcome)
            elif attempt.status in {"PLANNED", "RUNNING"}:
                attempt.status = "CANCELLED"
                attempt.finished_at = now
                attempt.outcome = {
                    "code": "RUN_CANCELLED",
                    "message": "operator cancel stopped this attempt before it finished",
                }
                branch.status = "STOPPED"
                branch.stop_reason = "operator cancel terminated in-flight workers"
                branch.updated_at = now
        for attempt in result.attempts:
            if attempt.status in {"PLANNED", "RUNNING"}:
                attempt.status = "CANCELLED"
                attempt.finished_at = now
                attempt.outcome = {
                    "code": "RUN_CANCELLED",
                    "message": "operator cancel stopped this attempt before it finished",
                }
        for branch in result.branches:
            if branch.status in {"PENDING", "LEASED", "RUNNING"}:
                branch.status = "STOPPED"
                branch.stop_reason = "operator cancel terminated in-flight workers"
                branch.updated_at = now
        result.state = "CANCELLED"
        result.stop_reason = "cooperative cancellation"
        self._checkpoint(result)

    def _mark_operator_cancelled(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        exc: ProviderError,
    ) -> None:
        now = _utc_now()
        details = dict(exc.details) if isinstance(exc.details, Mapping) else {}
        attempt.status = "CANCELLED"
        attempt.finished_at = now
        attempt.outcome = {
            "code": "RUN_CANCELLED",
            "message": exc.message,
            "ambiguous": False,
        }
        if details:
            attempt.outcome["details"] = details
        tokens = details.get("total_tokens")
        if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0:
            usage = details.get("usage") if isinstance(details.get("usage"), Mapping) else {}
            receipt: dict[str, Any] = {
                "total_tokens": tokens,
                "provider_call_count": 1,
                "tool_receipts": [],
            }
            for key in ("input_tokens", "output_tokens", "cost"):
                value = usage.get(key) if isinstance(usage, Mapping) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    receipt[key] = value
            attempt.receipt = receipt
            result.provider_receipts.append(dict(receipt))
        branch.status = "STOPPED"
        branch.stop_reason = "operator cancel terminated the in-flight worker"
        branch.updated_at = now

    def _urls_kept_from_trace(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        reconciled: ProviderReceipt | None,
    ) -> dict[str, Any]:
        """Keep retrieved URLs, then record that this happened before a loss.

        Prior attempts on the lens and the reconciled preassigned session
        both count. The flag is false only when this attempt is already in
        ``failed_branches``.
        """

        rows: list[Mapping[str, Any]] = []
        for previous in result.attempts:
            if (
                previous.branch_id != branch.branch_id
                or previous.attempt_id == attempt.attempt_id
            ):
                continue
            for row in previous.tool_receipts or ():
                if isinstance(row, Mapping):
                    rows.append(row)
        if reconciled is not None:
            kept_rows = tuple(
                dict(item)
                for item in reconciled.tool_receipts
                if isinstance(item, Mapping)
            )
            attempt.tool_receipts = kept_rows
            rows.extend(kept_rows)
        before = sum(
            1
            for row in result.sources
            if str(row.get("branch_id") or "") == branch.branch_id
        )
        already_lost = any(
            row.get("attempt_id") == attempt.attempt_id
            for row in result.failed_branches
        )
        self._keep_partial_trace_sources(result, branch, tuple(rows))
        after = sum(
            1
            for row in result.sources
            if str(row.get("branch_id") or "") == branch.branch_id
        )
        return {
            "consulted": True,
            "session_id": attempt.session_id,
            "reconciled": reconciled is not None,
            "sources_kept": max(0, after - before),
            "recorded_before_lost": not already_lost,
        }

    def _schedule_emit_after_ambiguous(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        *,
        sources_kept: int,
    ) -> bool:
        """Plan an emit retry when the cap still has room and URLs were kept."""

        attempt_count = sum(
            1 for item in result.attempts if item.branch_id == branch.branch_id
            and (item.outcome or {}).get("code") not in MCP_INFRA_RETRY_CODES
        )
        if sources_kept < 1 or not self._empty_retry_applies(result, branch):
            return False
        if attempt_count >= self._empty_lens_cap(result, branch.branch_id):
            return False
        if str(branch.next_possible_step or "").startswith("Reassigned mission:"):
            return False
        if any(
            existing.retry_of_attempt_id == attempt.attempt_id
            for existing in result.attempts
        ):
            return False
        urls = [
            str(row.get("url"))
            for row in result.sources
            if str(row.get("branch_id") or "") == branch.branch_id
            and isinstance(row.get("url"), str)
        ]
        self._remember_seed_urls(result, branch.branch_id, urls)
        branch.next_possible_step = EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION
        branch.stop_reason = None
        branch.status = "RUNNING"
        self._new_attempt(
            result,
            branch,
            retry_of_attempt_id=attempt.attempt_id,
            resume_prior_session=True,
        )
        self._checkpoint(result)
        return True

    def _retain_provider_failure_receipt(
        self,
        result: ControllerResult,
        attempt: DynamicAttempt,
        exc: ProviderError,
    ) -> None:
        """Keep physical-call evidence before any retry or wave refill."""
        details = exc.details if isinstance(exc.details, Mapping) else {}
        retained_receipt = details.get("receipt")
        if (isinstance(retained_receipt, Mapping)
            and retained_receipt.get("session_id") == attempt.session_id
            and retained_receipt.get("attempt_id") == attempt.attempt_id):
            attempt.receipt = deepcopy(dict(retained_receipt))
            if not any(row.get("attempt_id") == attempt.attempt_id for row in result.provider_receipts):
                result.provider_receipts.append(deepcopy(attempt.receipt))

    def _block_provider_failure(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        exc: ProviderError,
    ) -> bool:
        details = exc.details if isinstance(exc.details, Mapping) else {}
        self._retain_provider_failure_receipt(result, attempt, exc)
        if exc.code in MCP_FAILURE_CODES and not exc.ambiguous:
            attempt.status = "FAILED"
            attempt.finished_at = attempt.finished_at or _utc_now()
            attempt.outcome = {"code": exc.code, "message": exc.message,
                               "ambiguous": False, "details": deepcopy(dict(details))}
            if any(item.retry_of_attempt_id == attempt.attempt_id for item in result.attempts):
                self._checkpoint(result)
                return False
        if details.get("retried"):
            self._emit(
                "attempt_retried",
                {
                    "attempt_id": attempt.attempt_id,
                    "reason": (
                        "structuredOutputError"
                        if details.get("structured_output_error")
                        else str(details.get("stop_reason") or "cancelled")
                    ),
                    "session_id": attempt.session_id,
                    "num_turns": details.get("num_turns"),
                    "structured_output_error": details.get("structured_output_error"),
                },
            )
        if exc.ambiguous:
            try:
                reconciled = self.provider.reconcile(
                    attempt.session_id, trace_dir=self._trace_dir()
                )
            except ProviderError:
                # A never-started call's trace often has only the requested
                # alias. That identity error must not replace the original
                # failure or wipe sibling lots (issue #32).
                reconciled = None
            if reconciled is not None:
                attempt.status = "AMBIGUOUS"
                attempt.resolved_model = reconciled.resolved_model
                attempt.receipt = reconciled.to_dict()
                result.provider_receipts.append(reconciled.to_dict())
            else:
                attempt.status = "AMBIGUOUS"
        else:
            attempt.status = (
                "BLOCKED_MODEL_OR_TRACE"
                if exc.code == "BLOCKED_MODEL_OR_TRACE"
                else "FAILED"
            )
        attempt.finished_at = _utc_now()
        attempt.outcome = {
            "code": exc.code,
            "message": exc.message,
            "ambiguous": exc.ambiguous,
        }
        if exc.details is not None:
            attempt.outcome["details"] = exc.details
            receipts = exc.details.get("tool_receipts")
            if isinstance(receipts, list):
                attempt.tool_receipts = tuple(
                    dict(item) for item in receipts if isinstance(item, Mapping)
                )
                self._keep_partial_trace_sources(result, branch, attempt.tool_receipts)
        reconciliation = None
        if exc.code == "PROVIDER_INVOCATION_AMBIGUOUS":
            reconciliation = self._urls_kept_from_trace(
                result,
                branch,
                attempt,
                reconciled if exc.ambiguous else None,
            )
            attempt.outcome["reconciliation"] = reconciliation
            if self._schedule_emit_after_ambiguous(
                result,
                branch,
                attempt,
                sources_kept=int(reconciliation["sources_kept"]),
            ):
                return False
        branch.status = "BLOCKED"
        if reconciliation is not None:
            kept = int(reconciliation["sources_kept"])
            branch.stop_reason = (
                "PROVIDER_INVOCATION_AMBIGUOUS: reconciled the preassigned session "
                f"and kept {kept} retrieved URL(s) before marking this lens lost."
            )
            branch.next_possible_step = (
                "The preassigned session was reconciled. Retrieved URLs are on the ledger."
                if kept
                else "The preassigned session was reconciled and held no retrieved URL."
            )
        else:
            branch.stop_reason = (
                "Provider execution could not be safely reconciled; retry would risk "
                "duplicating external work."
            )
            branch.next_possible_step = (
                "Provide explicit authorization to inspect/reconcile the provider session."
                if exc.ambiguous
                else "Resolve the provider/model/access failure, then explicitly resume this run."
            )
        failure = {
            "branch_id": branch.branch_id,
            "attempt_id": attempt.attempt_id,
            "code": exc.code,
            "message": exc.message,
        }
        if exc.details is not None:
            failure["details"] = exc.details
        result.failed_branches.append(failure)
        result.error = {"code": "PARTIAL_PROVIDER_FAILURE", "message": exc.message}
        if exc.code == TOOL_POLICY_VIOLATION:
            self._emit("tool_policy_violation", failure)
        self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
        self._checkpoint(result)
        return True

    def _fail_worker_output_missing(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        exc: ProviderError,
    ) -> None:
        """Record WORKER_OUTPUT_MISSING on the same empty-lens resume path.

        Parse-missing is not a provider outage: the session returned nothing
        ingestible. Intra-wave retry is planned before this writes FAILED;
        the attempt cap is the same sealed ceiling as INITIAL_PHASE_EMPTY.
        """

        attempt.status = "FAILED"
        attempt.finished_at = _utc_now()
        attempt.outcome = {
            "staged": False,
            "code": "WORKER_OUTPUT_MISSING",
            "message": exc.message,
            "ambiguous": exc.ambiguous,
        }
        if exc.details is not None:
            attempt.outcome["details"] = exc.details
        contract_misses = self._contract_retry_miss_count(result, branch.branch_id)
        retryable = (
            self._empty_retry_applies(result, branch)
            and contract_misses < self._empty_lens_cap(result, branch.branch_id)
        )
        branch.updated_at = _utc_now()
        if retryable:
            branch.stop_reason = None
            branch.next_possible_step = EMPTY_LENS_RETRY_INSTRUCTION
            self._checkpoint(result)
            return
        message = (
            "Worker returned no parseable output; this is not a finished title."
        )
        if self._park_exhausted_roster_member(
            result,
            branch,
            attempt,
            code="WORKER_OUTPUT_MISSING",
            message=message,
            retry_step=EMPTY_LENS_RETRY_INSTRUCTION,
            contract_misses=contract_misses,
        ):
            return
        branch.status = "BLOCKED"
        branch.stop_reason = message
        branch.next_possible_step = EMPTY_LENS_RETRY_INSTRUCTION
        result.failed_branches.append(
            {
                "branch_id": branch.branch_id,
                "attempt_id": attempt.attempt_id,
                "code": "WORKER_OUTPUT_MISSING",
                "message": branch.stop_reason,
            }
        )
        result.error = {
            "code": "PARTIAL_PROVIDER_FAILURE",
            "message": branch.stop_reason,
        }
        self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
        self._checkpoint(result)

    @staticmethod
    def _attempt_is_incomplete(
        output: Mapping[str, Any],
        receipt: ProviderReceipt,
        *,
        assigned_local_documents: bool = False,
    ) -> bool:
        """True when the lens did not finish a retrieval title.

        Frozen NONE never retries for missing tools: that path has no tools
        by contract. A BATCHES NONE worker handed local_source_documents
        still fails if it emits neither a claim nor a gap — that is not an
        honest empty search. An explicit nothing-to-report is a gap. An
        executed receipt whose payload has no claims, gaps, verification
        results, proposals, coverage, or retrieved sources is empty
        whatever the title says.
        Scripted fixtures that omit num_turns stay COMPLETED unless the
        assigned-document contract fails. Grok-cli with zero executed
        receipts and no claims is incomplete even if stop_reason looks
        finished. Named tools are not receipts. A plan-like stop_reason is
        incomplete even after tools. ASSIGNED always has URLs, so zero
        executed receipts is incomplete the same as WEB.
        """

        return (
            initial_phase_empty_retry_step(
                output,
                receipt,
                assigned_local_documents=assigned_local_documents,
            )
            is not None
        )

    @staticmethod
    def _empty_retry_applies(
        result: ControllerResult, branch: DynamicBranch
    ) -> bool:
        """True when this branch may retry an INITIAL_PHASE_EMPTY attempt.

        Host follow-up retries the same finite target batch. CLIENT_SELECTED
        retries every roster member. LEGACY_DYNAMIC retries
        the branches the controller grew itself: a branch born mid-run from a
        worker proposal (AUTO) is exactly as entitled to a second turn as a
        roster lens, and its first empty turn is a stumble, not a verdict.
        The principal keeps its fail-closed behaviour.
        """

        if phase_purpose(branch.branch_id) not in {"discovery", "web_followup"}:
            return False
        plan = (result.telemetry.get("search_plan") or {}).get("declared") or {}
        if plan.get("default") in {"x_first", "parallel"}:
            return True
        if result.selection_mode == "CLIENT_SELECTED":
            return True
        return branch.parent_branch_id is not None

    @staticmethod
    def _empty_lens_cap(result: ControllerResult, branch_id: str) -> int:
        raw = (result.telemetry.get("partial_roster_retry_until") or {}).get(branch_id)
        try:
            granted = int(raw)
        except (TypeError, ValueError):
            granted = EMPTY_LENS_ATTEMPT_CAP
        return max(EMPTY_LENS_ATTEMPT_CAP, granted)

    @staticmethod
    def _should_pause_partial_roster(result: ControllerResult) -> bool:
        return isinstance((result.request or {}).get("preset"), Mapping)

    def _record_required_tool_outcome(
        self, result: ControllerResult, branch: DynamicBranch, attempt: DynamicAttempt
    ) -> None:
        """Annotate tool misses inside the permitted retrieval-to-merge enrichment."""

        if (
            result.selection_mode != "CLIENT_SELECTED"
            or result.route_mode != "PANEL"
            or branch.status != "MERGED"
        ):
            return
        binding = result.roster_bindings.get(branch.branch_id) or {}
        if branch.branch_id != f"branch:roster:{binding.get('member_id')}":
            return
        from .roster_delivery import derive_roster_delivery

        # Reuse delivery's member-wide rule without serializing the run's
        # sources, claims or journal for each merge.
        delivery = derive_roster_delivery({
            "roster_members": [binding],
            "roster_bindings": result.roster_bindings,
            "branches": [{"branch_id": branch.branch_id, "status": branch.status}],
            "attempts": [
                {"branch_id": item.branch_id, "tool_receipts": list(item.tool_receipts)}
                for item in result.attempts if item.branch_id == branch.branch_id
            ],
            "telemetry": {"required_tools_by_branch": result.telemetry.get("required_tools_by_branch", {})},
        })
        miss = next(iter(delivery.get("required_tool_misses") or []), None)
        if miss is None:
            return
        notice = {
            **deepcopy(dict(miss)), "attempt_id": attempt.attempt_id,
            "scope": "all_attempts_for_member",
        }
        if (attempt.outcome or {}).get("required_tool_outcome") == notice:
            return
        # Merge status and existing codes remain intact; this is a degradation
        # notice, not a failed attempt or another retry. Persist it before the
        # catalog freezes the staged=False terminal outcome.
        attempt.outcome = {**(attempt.outcome or {}), "required_tool_outcome": notice}
        self._emit("required_tool_not_used", notice)

    def _record_search_plan_outcome(
        self, result: ControllerResult, branch: DynamicBranch, attempt: DynamicAttempt,
    ) -> None:
        observation = (attempt.outcome or {}).get("search_plan")
        if not isinstance(observation, Mapping):
            return
        if observation.get("effective") not in {"x_first", "parallel"}:
            return
        if observation["compliance"] == "order_unobservable":
            attempt.outcome["search_plan_notice"] = "SEARCH_PLAN_ORDER_UNOBSERVABLE"
            return
        if observation["compliance"] not in {"missing_tools", "wrong_first_action", "wrong_first_turn"}:
            return
        attempt.outcome["code"] = "SEARCH_PLAN_NOT_FOLLOWED"
        self._emit("search_plan_not_followed", {"attempt_id": attempt.attempt_id,
            "branch_id": branch.branch_id, **deepcopy(dict(observation))})
        if self._contract_retry_miss_count(result, branch.branch_id) < self._empty_lens_cap(result, branch.branch_id):
            tool = "parallel" if observation["effective"] == "parallel" else "XSearch"
            branch.next_possible_step = concrete_tool_retry_instruction(self._starter_queries(result, branch), tool)
            branch.stop_reason = None
            # The useful output is already merged. Keep the logical lane open
            # for its bounded repair rather than laundering it into empty output.
            branch.status = "RUNNING"

    def _block_empty_roster_delivery(self, result: ControllerResult) -> bool:
        """BLOCK when a client roster merged nobody.

        COMPLETED means at least one declared member merged. Preset
        PARTIAL_ROSTER pauses earlier, while an owner input is still open.
        Returns True when this run was blocked.
        """

        if result.selection_mode != "CLIENT_SELECTED":
            return False
        from .roster_delivery import derive_roster_delivery

        delivery = derive_roster_delivery(result.to_dict())
        declared = int(delivery.get("declared") or 0)
        if declared < 1 or int(delivery.get("merged") or 0) > 0:
            return False
        message = (
            f"CLIENT_SELECTED roster merged 0 of {declared} declared members; "
            "COMPLETED requires at least one merged member."
        )
        result.state = "BLOCKED"
        result.error = {"code": "ROSTER_DELIVERY_EMPTY", "message": message}
        result.stop_reason = message
        self._emit("run_blocked", {"code": "ROSTER_DELIVERY_EMPTY"})
        return True

    def _park_exhausted_roster_member(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        *,
        code: str,
        message: str,
        retry_step: str,
        contract_misses: int,
    ) -> bool:
        """Park a preset member at the empty-lens cap instead of BLOCKED.

        Returns True when the branch was parked. After an owner-authorized
        extra attempt the cap is higher than the sealed cap and a further
        miss blocks.
        """

        if not self._should_pause_partial_roster(result):
            return False
        if contract_misses > EMPTY_LENS_ATTEMPT_CAP:
            return False
        binding = result.roster_bindings.get(branch.branch_id) or {}
        role = str(binding.get("member_id") or "").strip() or branch.branch_id.rsplit(":", 1)[-1]
        request_id = f"input-request:partial-roster:{role}"
        if any(item.request_id == request_id for item in result.pending_input_requests):
            return False
        branch.status = "WAITING_FOR_INPUT"
        branch.stop_reason = message
        branch.next_possible_step = retry_step
        prompt = (
            f"ROSTER PARTIALLY DELIVERED: member {role} exhausted the empty-lens "
            f"retry cap ({code} after {contract_misses} attempts). "
            "Reply accept_partial to seal the remaining panel, or retry_member "
            "to relaunch only this lens."
        )
        result.pending_input_requests.append(
            validate_pending_input_request(
                PendingInputRequest(
                    request_id=request_id,
                    kind=InputRequestKind.PARTIAL_ROSTER,
                    state=InputLifecycleState.OPEN,
                    branch_id=branch.branch_id,
                    attempt_id=attempt.attempt_id,
                    followup_id=f"partial-roster:{role}",
                    prompt=prompt[:4000],
                    response_schema=dict(FOLLOWUP_RESPONSE_SCHEMA),
                    created_at=_utc_now(),
                )
            )
        )
        self._emit(
            "research_input_requested",
            {
                "request_id": request_id,
                "kind": "PARTIAL_ROSTER",
                "branch_id": branch.branch_id,
            },
        )
        self._checkpoint(result)
        return True

    @staticmethod
    def _batches_lots_are_terminal(result: ControllerResult) -> bool:
        """True when every BATCHES lot member has left the runnable set."""

        for branch in result.branches:
            if branch.branch_id in {
                ROSTER_ROOT_BRANCH_ID,
                BATCHES_SYNTHESIS_BRANCH_ID,
            }:
                continue
            if branch.status not in {"MERGED", "STOPPED", "BLOCKED"}:
                return False
        return True

    def _branch_is_runnable(
        self, result: ControllerResult, branch: DynamicBranch
    ) -> bool:
        """True when this branch may enter the next provider wave.

        PENDING/LEASED are the normal queue. A RUNNING branch is requeued only
        when its last attempt failed a retryable output contract once and the
        mode allows that retry: the catalog already recorded RUNNING, so the
        retry must not write PENDING. Do not requeue a RUNNING attempt still
        in flight, or a RUNNING branch whose last attempt already COMPLETED
        (those wait for merge).
        """

        if branch.branch_id == ROSTER_ROOT_BRANCH_ID:
            return False
        if phase_purpose(branch.branch_id) == "web_followup":
            batches = (result.telemetry.get("web_followup") or {}).get("branches") or {}
            current = batches.get(branch.branch_id) or {}
            for other in result.branches:
                prior = batches.get(other.branch_id) or {}
                if (prior.get("member_id") == current.get("member_id")
                    and int(prior.get("chunk_index", 0)) < int(current.get("chunk_index", 0))
                    and other.status not in {"MERGED", "STOPPED", "BLOCKED"}):
                    return False
        if branch.branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            if not self._batches_lots_are_terminal(result):
                return False
        if branch.status in {"PENDING", "LEASED"}:
            return True
        if branch.status != "RUNNING" or not self._empty_retry_applies(result, branch):
            return False
        attempts = [
            attempt
            for attempt in result.attempts
            if attempt.branch_id == branch.branch_id
        ]
        if any(attempt.status == "RUNNING" for attempt in attempts):
            return False
        if any(attempt.status == "PLANNED" for attempt in attempts):
            return True
        if not attempts:
            return False
        last = attempts[-1]
        if not self._is_contract_retry_miss(last):
            return False
        misses = self._contract_retry_miss_count(result, branch.branch_id)
        if misses < self._empty_lens_cap(result, branch.branch_id):
            return True
        # The empty-lens cap counts every contract miss. A first
        # SOURCE_PARENT_MISSING still gets its one retry after that cap
        # (two empty titles, then a malformed graph on the reassignment).
        # The handler blocks a second parent miss, so this allowance is
        # exactly one extra wave and both paths stay in agreement.
        return (
            (last.outcome or {}).get("code") == "SOURCE_PARENT_MISSING"
            and self._source_parent_missing_count(result, branch.branch_id) == 1
        )

    @staticmethod
    def _is_contract_retry_miss(attempt: DynamicAttempt) -> bool:
        """True when this attempt is a retryable output-contract miss.

        INITIAL_PHASE_EMPTY and WORKER_OUTPUT_MISSING are written FAILED
        before they become COMPLETED. SOURCE_PARENT_MISSING is detected
        after retrieval already sealed COMPLETED; catalog immutability
        forbids rewriting that row FAILED.
        """

        if (attempt.outcome or {}).get("code") not in CONTRACT_RETRY_CODES:
            return False
        if attempt.status == "FAILED":
            return True
        return (
            attempt.status == "COMPLETED"
            and (attempt.outcome or {}).get("staged") is False
        )

    @classmethod
    def _contract_retry_miss_count(
        cls,
        result: ControllerResult,
        branch_id: str,
        *,
        excluding_attempt_id: str | None = None,
    ) -> int:
        """Contract misses already recorded on one logical branch.

        Retry planning and terminal failure handling must agree on this
        number. Counting a COMPLETED-but-unmerged retrieval in one place and
        not the other let a second miss refuse a retry while the failure
        handler still believed the branch was retryable, stranding it RUNNING
        with no attempt and outside ``failed_branches``.
        """

        return sum(
            1
            for attempt in result.attempts
            if attempt.branch_id == branch_id
            and attempt.attempt_id != excluding_attempt_id
            and cls._is_contract_retry_miss(attempt)
        )

    @classmethod
    def _source_parent_missing_count(
        cls,
        result: ControllerResult,
        branch_id: str,
        *,
        excluding_attempt_id: str | None = None,
    ) -> int:
        """Parent-miss rows on one branch. Empty-lens misses are not included.

        The empty-lens cap and this count are different budgets. A branch
        that already spent INITIAL_PHASE_EMPTY attempts still gets the one
        SOURCE_PARENT_MISSING retry the merge handler promises.
        """

        return sum(
            1
            for attempt in result.attempts
            if attempt.branch_id == branch_id
            and attempt.attempt_id != excluding_attempt_id
            and cls._is_contract_retry_miss(attempt)
            and (attempt.outcome or {}).get("code") == "SOURCE_PARENT_MISSING"
        )

    def _starter_queries(
        self, result: ControllerResult, branch: DynamicBranch
    ) -> list[str]:
        binding = result.roster_bindings.get(branch.branch_id) or {}
        raw = binding.get("starter_queries") or []
        if not isinstance(raw, list):
            return []
        return [str(item).strip() for item in raw if str(item).strip()]

    def _member_mission(self, result: ControllerResult, branch: DynamicBranch) -> str:
        binding = result.roster_bindings.get(branch.branch_id) or {}
        mission = str(binding.get("mission") or "").strip()
        focus = str(binding.get("focus") or "").strip()
        text = (
            f"{mission} Focus: {focus}"
            if mission and focus
            else mission or focus or str(branch.objective or "")
        )
        return " ".join(text.split())

    def _repeat_plan_needs_sibling(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        receipt: Any,
    ) -> bool:
        """True when this attempt and every prior one on the branch called no tools.

        That streak resumes through the cap. A tool receipt, a preset, or a
        prior attempt that did call tools leaves the fifth-attempt reassignment
        available for a tool-using empty payload.
        """

        if self._should_pause_partial_roster(result):
            return False
        if (result.telemetry.get("reassignment_attempt_by_branch") or {}).get(branch.branch_id):
            return False
        if _receipt_tool_count(receipt) != 0:
            return False
        prior = [
            item
            for item in result.attempts
            if item.branch_id == branch.branch_id and item.attempt_id != attempt.attempt_id
        ]
        if not prior:
            return False
        return all(_receipt_tool_count(item.receipt) == 0 for item in prior)

    def _sibling_method_for_reassignment(
        self, result: ControllerResult, origin_branch_id: str
    ) -> tuple[Mapping[str, Any], str] | None:
        """Sibling method for a reassignment prompt. The plan-only method stays off it."""

        noted = result.telemetry.get("lost_member_reassigned_to") or {}
        if not isinstance(noted, Mapping) or noted.get("branch_id") != origin_branch_id:
            return None
        sibling = noted.get("reassigned_to")
        if not isinstance(sibling, str) or not sibling:
            return None
        selected = [
            item
            for item in result.profile_selections
            if item.get("branch_id") == sibling and isinstance(item.get("specialist_method"), Mapping)
        ]
        if not selected:
            return None
        item = selected[-1]
        ref = item.get("profile_ref") if isinstance(item.get("profile_ref"), Mapping) else {}
        sha = ref.get("content_sha256")
        if not isinstance(sha, str) or not sha:
            return None
        return item["specialist_method"], sha

    def _assign_reassigned_claims_to_sibling(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        claim_ids_before: set[str],
    ) -> bool:
        """Store this attempt's claims on the sibling. Returns True when any moved."""

        planned = (result.telemetry.get("reassignment_attempt_by_branch") or {}).get(
            branch.branch_id
        )
        if planned != attempt.attempt_id:
            return False
        noted = result.telemetry.get("lost_member_reassigned_to") or {}
        sibling = (
            noted.get("reassigned_to")
            if isinstance(noted, Mapping) and noted.get("branch_id") == branch.branch_id
            else None
        )
        if not isinstance(sibling, str) or not sibling:
            return False
        moved = False
        for claim in result.claims:
            if claim.get("claim_id") in claim_ids_before:
                continue
            if claim.get("owner_branch_id") != branch.branch_id:
                continue
            claim["owner_branch_id"] = sibling
            moved = True
        return moved

    def _reassign_sibling(
        self, result: ControllerResult, branch: DynamicBranch
    ) -> str | None:
        others = [
            other
            for other in result.branches
            if other.branch_id not in {branch.branch_id, ROSTER_ROOT_BRANCH_ID}
            and not verification_branch_id(other.branch_id)
        ]
        with_claims = [
            other
            for other in others
            if any(str(row.get("branch_id") or "") == other.branch_id for row in result.claims)
        ]
        pool = with_claims or others
        if not pool:
            return None
        merged = [other for other in pool if other.status == "MERGED"]
        return (merged or pool)[0].branch_id

    def _sibling_source_urls(
        self, result: ControllerResult, sibling_branch_id: str | None
    ) -> list[str]:
        if not sibling_branch_id:
            return []
        urls: list[str] = []
        for row in result.sources:
            if str(row.get("branch_id") or "") != sibling_branch_id:
                continue
            url = row.get("url")
            if isinstance(url, str) and (
                url.startswith("http://") or url.startswith("https://")
            ) and url not in urls:
                urls.append(url)
        return urls

    @staticmethod
    def _remember_seed_urls(
        result: ControllerResult, branch_id: str, urls: Sequence[str]
    ) -> None:
        result.telemetry.setdefault("empty_retry_seed_urls", {})[branch_id] = list(urls)
        if urls:
            result.telemetry.setdefault("seeded_source_counts", {})[branch_id] = len(urls)

    def _note_reassignment(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        sibling_branch_id: str | None,
    ) -> None:
        result.telemetry["lost_member_reassigned_to"] = {
            "branch_id": branch.branch_id,
            "reassigned_to": sibling_branch_id,
        }

    def _fail_initial_phase_empty(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        output: Mapping[str, Any],
        receipt: ProviderReceipt,
        *,
        assigned_local_documents: bool = False,
        invocation: ProviderInvocation | None = None,
    ) -> None:
        stop_reason = str(output.get("stop_reason") or "")
        attempt.status = "FAILED"
        attempt.resolved_model = receipt.resolved_model
        attempt.receipt = receipt.to_dict()
        attempt.finished_at = _utc_now()
        attempt.trace = {
            "sha256": receipt.trace_sha256,
            "path": receipt.trace_path,
            "tool_names": list(receipt.tool_names),
        }
        attempt.tool_receipts = tuple(deepcopy(receipt.tool_receipts))
        if not any(
            item.get("attempt_id") == receipt.attempt_id
            for item in result.provider_receipts
        ):
            result.provider_receipts.append(receipt.to_dict())
        result.attempt_outputs.setdefault(attempt.attempt_id, deepcopy(dict(output)))
        instruction = ""
        if invocation is not None and invocation.retry_instruction:
            instruction = str(invocation.retry_instruction)
        reassigned_attempt = instruction.startswith("Reassigned mission:")
        if assigned_local_documents:
            message = (
                "Lens had assigned local sources and returned an empty or unfinished result."
            )
        elif reassigned_attempt:
            message = (
                "Reassigned empty-lens mission still returned no finished title."
            )
        elif _receipt_tool_count(receipt):
            message = "Lens executed tool calls but returned an empty or unfinished result."
        else:
            message = "Lens stopped without using tools; this is not a finished title."
        outcome_code = (
            "REASSIGNMENT_EMPTY" if reassigned_attempt else "INITIAL_PHASE_EMPTY"
        )
        attempt.outcome = {
            "staged": False,
            "summary": output.get("summary"),
            "stop_reason": stop_reason,
            "code": outcome_code,
            "message": message,
            **({"search_plan": deepcopy(plan_observation)} if (
                plan_observation := ((result.telemetry.get("search_plan") or {}).get("attempts") or {}).get(attempt.attempt_id)
            ) is not None else {}),
        }
        contract_misses = self._contract_retry_miss_count(result, branch.branch_id)
        cap = self._empty_lens_cap(result, branch.branch_id)
        if reassigned_attempt:
            retry_step = instruction
            retryable = False
        elif phase_purpose(branch.branch_id) == "web_followup":
            # Retry the same frozen target batch with the existing empty-turn
            # allowance; a different member cannot inherit these target IDs.
            retry_step = self._empty_lens_strategy_step(result, branch, receipt)
            retryable = self._empty_retry_applies(result, branch) and contract_misses < cap
        elif (
            contract_misses == cap - 1
            and not self._repeat_plan_needs_sibling(result, branch, attempt, receipt)
            and self._empty_retry_applies(result, branch)
            and not assigned_local_documents
            and not self._should_pause_partial_roster(result)
        ):
            # Last slot, and this streak is not pure zero-tool. A zero-tool
            # streak stays off the sibling path except for the preset case
            # below. Presets used to park with no sibling at all.
            sibling = self._reassign_sibling(result, branch)
            retry_step = reassign_retry_instruction(
                sibling or "", self._member_mission(result, branch)
            )
            self._remember_seed_urls(
                result, branch.branch_id, self._sibling_source_urls(result, sibling)
            )
            self._note_reassignment(result, branch, sibling)
            retryable = True
        elif (
            self._should_pause_partial_roster(result)
            and contract_misses == cap - 1
            and _receipt_tool_count(receipt) == 0
            and all(
                _receipt_tool_count(item.receipt) == 0
                for item in result.attempts
                if item.branch_id == branch.branch_id
            )
            and self._empty_retry_applies(result, branch)
            and not assigned_local_documents
        ):
            # rs_01M4XTG602FZ22MFDX67KDTHVH: preset source-first-question
            # left community empty for five same-session resumes, then
            # parked PARTIAL_ROSTER. The end_turn short prompt had dropped
            # the seeded WebSearch. The fifth attempt now borrows a sibling.
            # An empty reassignment still parks below.
            sibling = self._reassign_sibling(result, branch)
            retry_step = reassign_retry_instruction(
                sibling or "", self._member_mission(result, branch)
            )
            self._remember_seed_urls(
                result, branch.branch_id, self._sibling_source_urls(result, sibling)
            )
            self._note_reassignment(result, branch, sibling)
            retryable = True
        else:
            if assigned_local_documents:
                retry_step = (
                    "Read the assigned documents in the prompt and emit claims or gaps."
                )
            else:
                retry_step = self._empty_lens_strategy_step(result, branch, receipt)
            retryable = (
                self._empty_retry_applies(result, branch) and contract_misses < cap
            )
        branch.updated_at = _utc_now()
        if retryable:
            # The catalog already recorded RUNNING at wave start. PENDING is
            # not a legal successor; the retry queue accepts this RUNNING
            # branch while its last attempt is INITIAL_PHASE_EMPTY.
            branch.stop_reason = None
            branch.next_possible_step = retry_step
            self._checkpoint(result)
            return
        blocked_message = (
            f"Initial-phase empty output (stop_reason={stop_reason!r}); "
            "this is not a finished title."
        )
        shown_attempts = sum(
            1 for item in result.attempts if item.branch_id == branch.branch_id
            and (item.outcome or {}).get("code") not in MCP_INFRA_RETRY_CODES
        )
        if self._park_exhausted_roster_member(
            result,
            branch,
            attempt,
            code="INITIAL_PHASE_EMPTY",
            message=blocked_message,
            retry_step=retry_step,
            contract_misses=max(contract_misses, shown_attempts),
        ):
            return
        branch.status = "BLOCKED"
        branch.stop_reason = blocked_message
        branch.next_possible_step = retry_step
        result.failed_branches.append(
            {
                "branch_id": branch.branch_id,
                "attempt_id": attempt.attempt_id,
                "code": "INITIAL_PHASE_EMPTY",
                "message": branch.stop_reason,
            }
        )
        result.error = {
            "code": "PARTIAL_PROVIDER_FAILURE",
            "message": branch.stop_reason,
        }
        self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
        self._checkpoint(result)

    def _block_member_merge_failure(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        exc: ControllerError,
    ) -> None:
        """Keep sibling lanes when one member's ledger cannot be merged.

        Grok already finished this attempt. Failing the whole CLIENT_SELECTED
        panel — or an AUTO wave on AMBIGUOUS_ROOT_CLAIM_ADJUDICATION —
        would throw away the other members' titles. SOURCE_PARENT_MISSING is
        retried once: a malformed graph is an output-contract miss, not a
        completed empty title. Earlier INITIAL_PHASE_EMPTY misses do not
        spend that retry.
        """

        prior = attempt.outcome or {}
        parent_failures = self._source_parent_missing_count(
            result, branch.branch_id, excluding_attempt_id=attempt.attempt_id
        )
        if (
            exc.code == "SOURCE_PARENT_MISSING"
            and self._empty_retry_applies(result, branch)
            and parent_failures < 1
        ):
            # Retrieval already sealed COMPLETED. Catalog forbids COMPLETED→FAILED.
            attempt.outcome = {
                **prior,
                "staged": False,
                "summary": prior.get("summary"),
                "stop_reason": prior.get("stop_reason"),
                "code": exc.code,
                "message": str(exc),
            }
            result.staged_results.pop(attempt.attempt_id, None)
            branch.stop_reason = None
            branch.next_possible_step = (
                "Emit sources whose parents exist in this JSON or the run ledger."
            )
            branch.updated_at = _utc_now()
            self._checkpoint(result)
            return

        branch.status = "BLOCKED"
        branch.stop_reason = (
            "Member output could not be merged into the shared ledger; "
            "siblings were preserved."
        )
        branch.next_possible_step = (
            "Inspect the named missing parent or collision, then rerun this lens."
        )
        branch.updated_at = _utc_now()
        attempt.outcome = {
            **prior,
            "staged": False,
            "summary": prior.get("summary"),
            "stop_reason": prior.get("stop_reason"),
            "branch_status": branch.status,
            "code": exc.code,
            "merge_error": {"code": exc.code, "message": str(exc)},
        }
        result.failed_branches.append(
            {
                "branch_id": branch.branch_id,
                "attempt_id": attempt.attempt_id,
                "code": exc.code,
                "message": str(exc),
            }
        )
        result.error = {"code": "PARTIAL_MEMBER_FAILURE", "message": str(exc)}
        result.staged_results.pop(attempt.attempt_id, None)
        self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
        self._checkpoint(result)

    def _block_member_checkpoint_failure(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        exc: Exception,
    ) -> None:
        """Keep sibling lanes when one member's catalog write cannot persist.

        CatalogError is not a ControllerError, so execute() used to leak it
        into supervise() and seal the whole panel. RUNNING → BLOCKED is a
        legal catalog transition; do not write PENDING to paper over it.
        """

        branch.status = "BLOCKED"
        branch.stop_reason = (
            "Member checkpoint could not be persisted; siblings were preserved."
        )
        branch.next_possible_step = (
            "Inspect the catalog lifecycle error, then rerun this lens."
        )
        branch.updated_at = _utc_now()
        if attempt.status == "RUNNING":
            attempt.status = "FAILED"
            attempt.finished_at = branch.updated_at
        prior = attempt.outcome or {}
        attempt.outcome = {
            **prior,
            "staged": False,
            "branch_status": branch.status,
            "checkpoint_error": {
                "code": getattr(exc, "code", "CATALOG_CHECKPOINT_FAILED"),
                "message": str(exc),
            },
        }
        if not any(
            item.get("attempt_id") == attempt.attempt_id
            for item in result.failed_branches
        ):
            result.failed_branches.append(
                {
                    "branch_id": branch.branch_id,
                    "attempt_id": attempt.attempt_id,
                    "code": "CATALOG_CHECKPOINT_FAILED",
                    "message": str(exc),
                }
            )
        result.error = {
            "code": "PARTIAL_MEMBER_FAILURE",
            "message": str(exc),
        }
        result.staged_results.pop(attempt.attempt_id, None)
        self._emit("branch_stopped", {"branch_id": branch.branch_id, "state": "BLOCKED"})
        self._checkpoint(result)

    def _stage_provider_result(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        provider_result: ProviderResult,
        retained_index: dict[str, dict[str, Any]],
        invocation: ProviderInvocation | None = None,
    ) -> None:
        receipt = provider_result.receipt
        if receipt.attempt_retried:
            self._emit(
                "attempt_retried",
                {
                    "attempt_id": attempt.attempt_id,
                    "reason": receipt.attempt_retry_reason or "cancelled",
                    "session_id": receipt.session_id,
                    "cli_stop_reasons": list(receipt.cli_stop_reasons),
                },
            )
        try:
            output, artifacts = self._namespace_provider_result(
                result, branch, attempt, provider_result
            )
        except ControllerError as exc:
            if exc.code != "AMBIGUOUS_ROOT_CLAIM_ADJUDICATION":
                raise
            # Isolate the offending branch only. Extra root-level claims stay
            # an error of this lane; siblings keep their staged results.
            attempt.status = "COMPLETED"
            attempt.resolved_model = receipt.resolved_model
            attempt.receipt = receipt.to_dict()
            attempt.finished_at = _utc_now()
            attempt.trace = {
                "sha256": receipt.trace_sha256,
                "path": receipt.trace_path,
                "tool_names": list(receipt.tool_names),
            }
            attempt.tool_receipts = tuple(deepcopy(receipt.tool_receipts))
            if not any(
                item.get("attempt_id") == receipt.attempt_id
                for item in result.provider_receipts
            ):
                result.provider_receipts.append(receipt.to_dict())
            attempt.outcome = {
                "staged": False,
                "summary": None,
                "stop_reason": None,
            }
            self._block_member_merge_failure(result, branch, attempt, exc)
            return
        # Retain bytes before marking the attempt terminal so a RetentionError
        # cannot leave COMPLETED without finished_at/outcome (checkpoint poison).
        before = set(retained_index)
        try:
            self._merge_artifacts(
                artifacts, result, retained_index, branch_id=branch.branch_id
            )
        except (ControllerError, RetentionError) as exc:
            if result.selection_mode != "CLIENT_SELECTED":
                raise
            wrapped = (
                exc
                if isinstance(exc, ControllerError)
                else ControllerError(getattr(exc, "code", "RETENTION_FAILED"), str(exc))
            )
            attempt.status = "COMPLETED"
            attempt.resolved_model = receipt.resolved_model
            attempt.receipt = receipt.to_dict()
            attempt.finished_at = _utc_now()
            attempt.trace = {
                "sha256": receipt.trace_sha256,
                "path": receipt.trace_path,
                "tool_names": list(receipt.tool_names),
            }
            attempt.tool_receipts = tuple(deepcopy(receipt.tool_receipts))
            if not any(
                item.get("attempt_id") == receipt.attempt_id
                for item in result.provider_receipts
            ):
                result.provider_receipts.append(receipt.to_dict())
            attempt.outcome = {
                "staged": False,
                "summary": None,
                "stop_reason": None,
            }
            self._block_member_merge_failure(result, branch, attempt, wrapped)
            return
        for tool_receipt in receipt.tool_receipts:
            self._emit(
                "tool_called",
                {
                    "attempt_id": attempt.attempt_id,
                    "session_id": attempt.session_id,
                    **deepcopy(tool_receipt),
                    "trace_sha256": receipt.trace_sha256,
                },
            )
        for source_id in sorted(set(retained_index) - before):
            self._emit(
                "source_retrieved",
                {
                    "attempt_id": attempt.attempt_id,
                    "source_id": source_id,
                    "artifact": retained_index[source_id],
                },
            )
        assigned_local_documents = bool(
            invocation.local_source_documents if invocation is not None else ()
        )
        observation = None
        if invocation is not None and invocation.resolved_search_plan is not None:
            from .search_plan import observe_plan_calls
            plan = invocation.resolved_search_plan
            observation = observe_plan_calls(plan.get("effective"), receipt.tool_receipts,
                                            plan.get("plan_required_tools"))
            observation.update(requested=plan.get("requested"), effective=plan.get("effective"),
                               reason=plan.get("reason"), branch_id=branch.branch_id)
            block = result.telemetry.setdefault("search_plan", {})
            block.setdefault("attempts", {})[attempt.attempt_id] = deepcopy(observation)
            binding = result.roster_bindings.get(branch.branch_id) or {}
            member_id = str(binding.get("member_id") or "principal")
            if branch.branch_id in {"branch:principal", _safe_id("branch", f"roster:{member_id}")}:
                # Count every result, including empty repairs, before any
                # terminal checkpoint. Proposal children cannot replace their
                # declaring member's primary summary.
                rows = [row for row in block["attempts"].values()
                        if row.get("branch_id") == branch.branch_id]
                block.setdefault("members", {})[member_id] = {
                    "first_attempt": deepcopy(rows[0]),
                    "final_compliance": observation["compliance"],
                    "attempt_count": len(rows),
                    "attempted_calls": {name: sum(row["attempted_calls"][name] for row in rows)
                                        for name in ("XSearch", "WebSearch", "WebFetch")},
                }
        if self._attempt_is_incomplete(
            output, receipt, assigned_local_documents=assigned_local_documents
        ):
            self._fail_initial_phase_empty(
                result,
                branch,
                attempt,
                output,
                receipt,
                assigned_local_documents=assigned_local_documents,
                invocation=invocation,
            )
            return
        attempt.status = "COMPLETED"
        attempt.resolved_model = receipt.resolved_model
        attempt.receipt = receipt.to_dict()
        attempt.finished_at = _utc_now()
        attempt.trace = {
            "sha256": receipt.trace_sha256,
            "path": receipt.trace_path,
            "tool_names": list(receipt.tool_names),
        }
        attempt.tool_receipts = tuple(deepcopy(receipt.tool_receipts))
        if not any(
            item.get("attempt_id") == receipt.attempt_id
            for item in result.provider_receipts
        ):
            result.provider_receipts.append(receipt.to_dict())
        result.staged_results[attempt.attempt_id] = {
            "branch_id": attempt.branch_id,
            "output": output,
        }
        result.attempt_outputs.setdefault(attempt.attempt_id, deepcopy(output))
        attempt.outcome = {
            "staged": True,
            "summary": output["summary"],
            "stop_reason": output["stop_reason"],
            **({"search_plan": observation} if observation is not None else {}),
        }
        self._emit(
            "attempt_retrieved",
            {"attempt_id": attempt.attempt_id, "branch_id": branch.branch_id},
        )

    def _terminalize_incomplete_attempts(
        self,
        result: ControllerResult,
        *,
        code: str,
        message: str,
    ) -> None:
        finished_at = result.completed_at or _utc_now()
        for attempt in result.attempts:
            missing_terminal_fields = not attempt.finished_at or attempt.outcome is None
            if attempt.status == "RUNNING" or (
                attempt.status
                in {
                    "COMPLETED",
                    "FAILED",
                    "AMBIGUOUS",
                    "BLOCKED_MODEL_OR_TRACE",
                    "CANCELLED",
                }
                and missing_terminal_fields
            ):
                attempt.status = "FAILED"
                attempt.finished_at = attempt.finished_at or finished_at
                attempt.outcome = attempt.outcome or {
                    "code": code,
                    "message": message,
                }

    def _namespace_provider_result(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        provider_result: ProviderResult,
    ) -> tuple[dict[str, Any], tuple[ProviderArtifact, ...]]:
        """Turn worker-local IDs into attempt-scoped durable identities.

        Known inputs keep their global identity.  All newly emitted IDs are
        namespaced before any retention or merge, so two physical workers may
        safely use common local names such as ``official`` or ``finding``.
        """

        output = provider_result.output.to_dict()
        known_sources = {source_id for source_id in branch.source_ids}
        local_source_map: dict[str, str] = {}
        for row in output["sources"]:
            local = str(row["source_id"])
            known = self._known_source_ref(result, branch, local)
            local_source_map[local] = (
                known
                if known in known_sources
                else _safe_id("source", f"{attempt.attempt_id}:{local}")
            )
        for row in output["sources"]:
            row["source_id"] = local_source_map[str(row["source_id"])]
            parent = row.get("parent_source_id")
            if parent:
                row["parent_source_id"] = local_source_map.get(
                    str(parent), self._known_source_ref(result, branch, parent)
                )
        for row in output.get("verification_results") or []:
            if not isinstance(row, dict):
                continue
            ids = row.get("source_ids") or []
            if isinstance(ids, list):
                row["source_ids"] = [
                    local_source_map.get(str(item), str(item))
                    for item in ids
                    if str(item)
                ]

        local_claim_map: dict[str, str] = {}
        batch = ((result.telemetry.get("web_followup") or {}).get("branches") or {}).get(branch.branch_id) or {}
        host_targets = {cid: result.telemetry["web_followup"]["targets"][cid]
                        for cid in batch.get("claim_ids", [])}
        known_claims = {str(claim["claim_id"]): claim for claim in result.claims}
        known_claim_ids = set(known_claims)
        known_claim_text = {
            str(claim["claim_id"]): claim.get("text") for claim in result.claims
        }
        # Root-level claims that turned out to be novel assertions rather than
        # adjudications: local id -> the root claim they now hang beneath.
        demoted_from_root: dict[str, str] = {}
        root_level = [row for row in output["claims"] if row.get("parent_claim_id") is None]
        if branch.root_claim_id and len(root_level) > 1:
            raise ControllerError(
                "AMBIGUOUS_ROOT_CLAIM_ADJUDICATION",
                "a rooted branch may adjudicate at most one root-level claim; novel claims must name a parent",
            )
        for row in output["claims"]:
            local = str(row["claim_id"])
            attempt_scoped = _safe_id("claim", f"{attempt.attempt_id}:{local}")
            # A worker row has one source/quote and a unique local ID. Several
            # rows may adjudicate one frozen target through parent_claim_id;
            # only this host batch may bind those rows to an existing claim.
            host_target_id = local if local in host_targets else str(row.get("parent_claim_id") or "")
            if host_target_id in host_targets:
                target = host_targets[host_target_id]
                canonical = known_claims.get(host_target_id) or {}
                if (text_sha256(str(row.get("text") or "")) == target["text_sha256"]
                        and text_sha256(str(target.get("text") or "")) == target["text_sha256"]
                        and text_sha256(str(canonical.get("text") or "")) == target["text_sha256"]
                        and canonical.get("owner_branch_id") == target["owner_branch_id"]
                        and target["member_id"] == batch["member_id"]):
                    local_claim_map[local] = host_target_id
                    # The inbound parent is a routing reference, not a new
                    # parent link. Keep the canonical claim's existing lineage.
                    row["parent_claim_id"] = canonical.get("parent_claim_id")
                else:
                    local_claim_map[local] = attempt_scoped
                    demoted_from_root[local] = host_target_id
                continue
            rooted = str(branch.root_claim_id) if branch.root_claim_id else None
            if rooted is None or row.get("parent_claim_id") is not None:
                local_claim_map[local] = attempt_scoped
                continue
            adjudicated = known_claim_text.get(rooted)
            if adjudicated is None or adjudicated == row.get("text"):
                # A branch explicitly adjudicating its known root claim
                # attaches to that claim.
                local_claim_map[local] = rooted
                continue
            # The worker filled the root slot with a different assertion. Its
            # identity is the root claim's, so aliasing would either overwrite
            # a merged claim or fail the run on CLAIM_ID_COLLISION. Keep the
            # finding under this attempt's namespace and hang it beneath the
            # claim the branch was spawned to investigate.
            local_claim_map[local] = attempt_scoped
            demoted_from_root[local] = rooted
            result.warnings.append(
                f"{attempt.attempt_id}: root-level claim {local!r} restated "
                f"neither the text nor the identity of {rooted}; kept as "
                f"{attempt_scoped} parented to it."
            )
            self._emit(
                "claim_demoted_from_root",
                {
                    "attempt_id": attempt.attempt_id,
                    "branch_id": branch.branch_id,
                    "claim_id": attempt_scoped,
                    "parent_claim_id": rooted,
                    "local_claim_id": local,
                    "reason": "ROOT_CLAIM_TEXT_DIVERGED",
                },
            )
        for row in output["claims"]:
            local = str(row["claim_id"])
            row["claim_id"] = local_claim_map[local]
            if local in demoted_from_root:
                row["parent_claim_id"] = demoted_from_root[local]
            elif row.get("parent_claim_id"):
                raw_parent = str(row["parent_claim_id"])
                row["parent_claim_id"] = (
                    local_claim_map.get(raw_parent)
                    or (raw_parent if raw_parent in known_claim_ids else None)
                    or _safe_id("claim", raw_parent)
                )
            if row.get("source_id"):
                row["source_id"] = local_source_map.get(
                    str(row["source_id"]),
                    self._known_source_ref(result, branch, row["source_id"]),
                )

        for row in output["branch_proposals"]:
            local = str(row["branch_id"])
            row["branch_id"] = _safe_id("worker-branch", f"{attempt.attempt_id}:{local}")
            row["source_ids"] = [
                local_source_map.get(
                    str(value), self._known_source_ref(result, branch, value)
                )
                for value in row["source_ids"]
            ]
            if row.get("root_claim_id"):
                row["root_claim_id"] = local_claim_map.get(
                    str(row["root_claim_id"]),
                    _safe_id("claim", str(row["root_claim_id"])),
                )
        for row in output["gaps"]:
            row["gap_id"] = _safe_id(
                "worker-gap", f"{attempt.attempt_id}:{row['gap_id']}"
            )
            if row.get("claim_id"):
                row["claim_id"] = local_claim_map.get(
                    str(row["claim_id"]), _safe_id("claim", str(row["claim_id"]))
                )
            row["source_ids"] = [
                local_source_map.get(
                    str(value), self._known_source_ref(result, branch, value)
                )
                for value in row["source_ids"]
            ]
        emitted_by_local = {
            local: next(
                item for item in output["sources"] if item["source_id"] == canonical
            )
            for local, canonical in local_source_map.items()
        }
        for row in output["coverage"]:
            local_item = str(row["item_id"])
            source_row = emitted_by_local.get(local_item)
            row["item_id"] = _safe_id(
                "coverage", f"{attempt.attempt_id}:{local_item}"
            )
            row.setdefault(
                "surface", result.request.get("social_scope") or "provider_visible_web"
            )
            row.setdefault(
                "scope_token",
                str(
                    result.request.get("social_scope")
                    or result.request.get("time_window")
                    or "run_request"
                ),
            )
            row.setdefault("url", source_row.get("url") if source_row else None)
            row.setdefault(
                "observed_at",
                source_row.get("observed_at") if source_row else _utc_now(),
            )
            row.setdefault("origin_source_id", local_source_map.get(local_item))
            row.setdefault("origin_event_id", None)

        artifacts = tuple(
            ProviderArtifact(
                source_id=local_source_map.get(artifact.source_id, artifact.source_id),
                url=artifact.url,
                media_type=artifact.media_type,
                raw_bytes=artifact.raw_bytes,
                tool_name=artifact.tool_name,
                trace_verified=artifact.trace_verified,
                final_url=artifact.final_url,
                payload_kind=artifact.payload_kind,
                raw_http_response_verified=artifact.raw_http_response_verified,
                tool_call_id=artifact.tool_call_id,
                tool_result_sha256=artifact.tool_result_sha256,
            )
            for artifact in provider_result.artifacts
        )
        return output, artifacts

    @staticmethod
    def _known_source_ref(
        result: ControllerResult, branch: DynamicBranch, raw: object
    ) -> str:
        direct = ResearchController._source_ref(result, raw)
        if direct in {source["source_id"] for source in result.sources}:
            return direct
        suffix = f":{raw}"
        candidates = [
            source_id for source_id in branch.source_ids if source_id.endswith(suffix)
        ]
        if len(candidates) == 1:
            return candidates[0]
        return direct

    @staticmethod
    def _latest_dispositions(result: ControllerResult) -> list[dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for revision in result.ledger_revisions:
            latest[revision["claim_id"]] = revision
        return [latest[key] for key in sorted(latest)]

    def _merge_staged_results(
        self,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
        claim_index: dict[str, dict[str, Any]],
        retained_index: dict[str, dict[str, Any]],
    ) -> None:
        attempt_index = {attempt.attempt_id: attempt for attempt in result.attempts}
        for attempt in result.attempts:
            staged = result.staged_results.get(attempt.attempt_id)
            if attempt.status != "COMPLETED" or staged is None:
                continue
            source_index.clear()
            source_index.update(
                {item["source_id"]: item for item in result.sources}
            )
            branch = branch_index[attempt.branch_id]
            output = staged["output"]
            try:
                new_sources = self._merge_sources(
                    tuple(output["sources"]), branch, result, source_index
                )
                moved_to_sibling = False
                if verification_branch_id(branch.branch_id):
                    added = []
                    input_requests = []
                else:
                    claim_ids_before = {row["claim_id"] for row in result.claims}
                    self._merge_claims(
                    tuple(output["claims"]),
                    branch,
                    result,
                    claim_index,
                    source_index,
                    retained_index,
                )
                    moved_to_sibling = self._assign_reassigned_claims_to_sibling(
                        result, branch, attempt, claim_ids_before
                    )
                    input_requests = self._merge_gaps(
                    tuple(output["gaps"]),
                    branch,
                    attempt,
                    result,
                    claim_index,
                    source_index,
                )
                    self._reconcile_actionable_gap_followups(result, branch)
                    self._merge_coverage(tuple(output["coverage"]), result)
                    if phase_purpose(branch.branch_id) != "web_followup":
                        self._project_absence_ledger(result)
                        self._challenge_thin_searches(result)
                    added = self._merge_branch_proposals(
                    tuple(output["branch_proposals"]),
                    branch,
                    result,
                    branch_index,
                    source_index,
                )
                # Recorded only once the ledger accepted this attempt: a
                # retrieval whose merge raised is not a contribution.
                result.summaries.append(
                    {"branch_id": branch.branch_id, "summary": str(output["summary"])}
                )
                branch.status = (
                    "MERGED" if phase_purpose(branch.branch_id) == "web_followup" else
                    "WAITING_FOR_INPUT"
                    if input_requests
                    else self._terminal_branch_status(output, result, branch)
                )
                if moved_to_sibling and not input_requests:
                    branch.status = "MERGED"
                    branch.stop_reason = (
                        "Reassigned mission merged on the sibling that already had claims."
                    )
                else:
                    branch.stop_reason = str(output["stop_reason"])
                branch.next_possible_step = next(
                    (
                        gap["exact_action"]
                        for gap in output["gaps"]
                        if gap.get("actionable")
                    ),
                    None,
                )
                branch.updated_at = _utc_now()
                attempt.outcome = {
                    **(attempt.outcome or {}),
                    "staged": False,
                    "summary": output["summary"],
                    "stop_reason": output["stop_reason"],
                    "branch_status": branch.status,
                }
                self._record_required_tool_outcome(result, branch, attempt)
                self._record_search_plan_outcome(result, branch, attempt)
                if phase_purpose(branch.branch_id) == "web_followup":
                    self._prepare_lineage(result)
                    update_web_followup(result)
                result.staged_results.pop(attempt.attempt_id, None)
                self._emit(
                    "branch_merged",
                    {
                        "branch_id": branch.branch_id,
                        "attempt_id": attempt.attempt_id,
                        "new_source_ids": [source["source_id"] for source in new_sources],
                        "new_branch_ids": [child.branch_id for child in added],
                    },
                )
                self._emit(
                    "branch_stopped",
                    {
                        "branch_id": branch.branch_id,
                        "state": branch.status,
                        "reason": output["stop_reason"],
                    },
                )
                self._emit("attempt_completed", attempt.to_dict())
                self._checkpoint(result)
            except ControllerError as exc:
                isolate = (
                    result.selection_mode == "CLIENT_SELECTED"
                    or exc.code == "AMBIGUOUS_ROOT_CLAIM_ADJUDICATION"
                )
                if not isolate:
                    raise
                self._block_member_merge_failure(result, branch, attempt, exc)

    def _fault(self, point: str, payload: Mapping[str, Any]) -> None:
        if self.fault_injector is not None:
            self.fault_injector(point, deepcopy(dict(payload)))

    def _new_result(
        self,
        payload: dict[str, Any],
        run_id: str,
        *,
        roster: Mapping[str, Any] | None = None,
        local_source_bundle: Mapping[str, Any] | None = None,
        prior_research_record: Mapping[str, Any] | None = None,
    ) -> ControllerResult:
        if roster is not None:
            return self._new_client_selected_result(
                payload,
                run_id,
                roster,
                local_source_bundle=local_source_bundle,
                prior_research_record=prior_research_record,
            )
        seed_ids = tuple(
            _safe_id("source", f"seed:{index + 1}")
            for index, _ in enumerate(payload.get("seed_urls", []))
        )
        local_ids = tuple(
            str(item["source_id"])
            for item in (local_source_bundle.get("sources", []) if local_source_bundle else [])
        )
        principal = DynamicBranch(
            branch_id="branch:principal",
            parent_branch_id=None,
            capability="DISCOVERY",
            objective=payload["question"],
            source_ids=seed_ids + local_ids,
            rationale="Start with the minimum sufficient single source-first worker.",
            origin_event_id=None,
            idempotency_key=_safe_id("branch-key", f"{run_id}:principal"),
        )
        result = ControllerResult(
            run_id=run_id,
            request=payload,
            provider_kind=self.provider_kind,
            test_mode=self.test_mode,
            local_source_bundle_sha256=(
                str(local_source_bundle["bundle_sha256"])
                if local_source_bundle is not None
                else None
            ),
            prior_research_record=(
                dict(prior_research_record)
                if isinstance(prior_research_record, Mapping)
                else None
            ),
            branches=[principal],
        )
        self._active_result = result
        principal.origin_event_id = self._emit(
            "run_started", {"run_id": run_id, "request": payload}
        )
        for index, url in enumerate(payload.get("seed_urls", [])):
            result.sources.append(
                {
                    "source_id": seed_ids[index],
                    "parent_source_id": None,
                    "discovered_via": None,
                    "kind": "signal" if is_social_url(url) else "lead",
                    "url": canonical_url(url),
                    "title": "Owner-provided seed",
                    "publisher": "",
                    "authority": "social_self_report" if is_social_url(url) else "none",
                    "scope": "about_the_post" if is_social_url(url) else "about_source_content",
                    "observed_at": _utc_now(),
                    "access_state": "observed",
                    "artifact_ref": None,
                    "exact_gap": "Seed must be retrieved and retained before it can support a disposition.",
                    "branch_id": principal.branch_id,
                    "origin_event_id": None,
                    "declared_audit_source": True,
                    "declaration_kind": "seed_url",
                    "discovered_by": [],
                }
            )
            source_event_id = self._emit(
                "signal_observed" if is_social_url(url) else "lead_extracted",
                {
                    "source_id": seed_ids[index],
                    "parent_source_id": None,
                    "url": canonical_url(url),
                    "origin": "owner_seed",
                },
            )
            result.sources[-1]["origin_event_id"] = source_event_id
        self._register_local_sources(
            result, principal.branch_id, local_source_bundle
        )
        self._checkpoint(result)
        return result

    def _register_local_sources(
        self,
        result: ControllerResult,
        branch_id: str,
        bundle: Mapping[str, Any] | None,
    ) -> None:
        if bundle is None:
            return
        rows = bundle.get("sources", [])
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, Mapping) or not isinstance(
                row.get("retained_artifact"), Mapping
            ):
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_INVALID", "local source provenance is incomplete"
                )
            retained = deepcopy(dict(row["retained_artifact"]))
            source_id = str(row["source_id"])
            if retained.get("source_id") != source_id:
                raise ControllerError(
                    "LOCAL_SOURCE_BUNDLE_INVALID", "local source artifact identity differs"
                )
            source = {
                "source_id": source_id,
                "parent_source_id": None,
                "discovered_via": None,
                "kind": "material",
                "url": None,
                "title": f"Owner-provided local source {index}",
                "publisher": "Owner-provided file",
                "authority": "primary_repository",
                "scope": "about_source_content",
                "observed_at": row["captured_at"],
                "access_state": "retrieved",
                "artifact_ref": {
                    "path": retained["canonical_path"],
                    "sha256": retained["canonical_sha256"],
                },
                "exact_gap": None,
                "branch_id": branch_id,
                "origin_event_id": None,
                "origin_bytes_verified": True,
                "payload_kind": "host_local_source_snapshot",
                "observed_urls": [],
                "version_of_source_id": None,
                "declared_audit_source": True,
                "declaration_kind": "local_source",
                "local_source_sha256": row["source_sha256"],
                "local_source_captured_at": row["captured_at"],
                "discovered_by": [],
            }
            result.retained_artifacts.append(retained)
            result.sources.append(source)
            source["origin_event_id"] = self._emit(
                "source_retrieved",
                {
                    "source_id": source_id,
                    "origin": "host_local_source",
                    "artifact": source["artifact_ref"],
                    "source_sha256": row["source_sha256"],
                    "captured_at": row["captured_at"],
                },
            )

    def _register_prior_sources(self, result: ControllerResult) -> None:
        """Put continuation-of sources on the child ledger as known_sources.

        A child worker may cite a parent ``source_id`` as ``parent_source_id``.
        Those ids live in ``prior_research_record``; without this copy they are
        not in ``result.sources`` and merge raises SOURCE_PARENT_MISSING.
        Ids that are in neither the prior record nor this run stay rejected.
        """

        prior = result.prior_research_record
        if not isinstance(prior, Mapping):
            return
        existing = {str(row.get("source_id")) for row in result.sources}
        legal_kinds = {
            "signal",
            "lead",
            "material",
            "corroborating",
            "contradictory",
            "echo",
        }
        for row in prior.get("sources") or []:
            if not isinstance(row, Mapping):
                continue
            raw_id = str(row.get("source_id") or "").strip()
            if not raw_id:
                continue
            source_id = _safe_id("source", raw_id)
            if source_id in existing:
                continue
            kind = str(row.get("kind") or "lead")
            if kind not in legal_kinds:
                kind = "lead"
            url = row.get("url")
            result.sources.append(
                {
                    "source_id": source_id,
                    "parent_source_id": None,
                    "kind": kind,
                    "url": canonical_url(url) if url else None,
                    "title": str(row.get("title") or ""),
                    "publisher": "",
                    "authority": "none",
                    "scope": "about_source_content",
                    "observed_at": _utc_now(),
                    "access_state": str(row.get("access_state") or "retrieved"),
                    "artifact_ref": None,
                    "exact_gap": None,
                    "branch_id": None,
                    "origin_event_id": None,
                    "declared_audit_source": False,
                    "declaration_kind": "prior_source",
                    "discovered_by": [
                        str(item)
                        for item in (row.get("discovered_by") or [])
                        if isinstance(item, str) and item
                    ],
                }
            )
            existing.add(source_id)
        prior_ids = tuple(
            str(row.get("source_id"))
            for row in result.sources
            if row.get("declaration_kind") == "prior_source"
        )
        if prior_ids:
            for branch in result.branches:
                extra = tuple(item for item in prior_ids if item not in branch.source_ids)
                if extra:
                    branch.source_ids = branch.source_ids + extra

    def _register_prior_claims(self, result: ControllerResult) -> None:
        """Put continuation-of claims on the child ledger as known_claims.

        A child worker may parent a new claim on a prior ``claim_id``. Ids are
        canonicalized so ``claim:claim:X`` matches ``claim:X``. A parent that
        is still missing after that lookup no longer empties the record: merge
        clears the link. Invented ids stay unlinked.
        """

        prior = result.prior_research_record
        if not isinstance(prior, Mapping):
            return
        existing = {str(row.get("claim_id")) for row in result.claims}
        projected: dict[str, Mapping[str, Any]] = {}
        for row in prior.get("claims") or []:
            if not isinstance(row, Mapping):
                continue
            raw_id = str(row.get("claim_id") or "").strip()
            if not raw_id:
                continue
            projected[_safe_id("claim", raw_id)] = row
        raw_ids = prior.get("known_claim_ids")
        if isinstance(raw_ids, list) and raw_ids:
            ordered_ids = [
                str(item).strip() for item in raw_ids if str(item).strip()
            ]
        else:
            ordered_ids = list(projected)
        for raw_id in ordered_ids:
            claim_id = _safe_id("claim", raw_id)
            if claim_id in existing:
                continue
            row = projected.get(claim_id, {})
            result.claims.append(
                {
                    "claim_id": claim_id,
                    "parent_claim_id": None,
                    "text": str(row.get("text") or ""),
                    "claim_type": "material",
                    "is_atomic": True,
                    "temporal_scope": "current_snapshot",
                    "owner_branch_id": row.get("owner_branch_id") if row else None,
                    "declaration_kind": "prior_claim",
                }
            )
            existing.add(claim_id)

    def _new_client_selected_result(
        self,
        payload: dict[str, Any],
        run_id: str,
        roster: Mapping[str, Any],
        *,
        local_source_bundle: Mapping[str, Any] | None = None,
        prior_research_record: Mapping[str, Any] | None = None,
    ) -> ControllerResult:
        """Materialize an exact client roster before any provider call."""

        validated = validate_roster(roster)
        topology = str(validated["topology"])
        seed_ids = tuple(
            _safe_id("source", f"seed:{index + 1}")
            for index, _ in enumerate(payload.get("seed_urls", []))
        )
        local_ids = tuple(
            str(item["source_id"])
            for item in (local_source_bundle.get("sources", []) if local_source_bundle else [])
        )
        root = DynamicBranch(
            branch_id=ROSTER_ROOT_BRANCH_ID,
            parent_branch_id=None,
            capability="DISCOVERY",
            objective=payload["question"],
            status="PENDING",
            source_ids=seed_ids + local_ids,
            rationale=(
                "Synthetic logical root for a CLIENT_SELECTED roster; "
                "no provider session is scheduled."
            ),
            origin_event_id=None,
            idempotency_key=_safe_id("branch-key", f"{run_id}:roster-root"),
        )
        result = ControllerResult(
            run_id=run_id,
            request=payload,
            provider_kind=self.provider_kind,
            test_mode=self.test_mode,
            route_mode=topology,
            route_reason=(
                f"CLIENT_SELECTED {topology} roster with "
                f"{len(validated['members'])} pinned member(s)."
            ),
            selection_mode="CLIENT_SELECTED",
            roster_sha256=validated["roster_sha256"],
            local_source_bundle_sha256=(
                str(local_source_bundle["bundle_sha256"])
                if local_source_bundle is not None
                else None
            ),
            prior_research_record=(
                dict(prior_research_record)
                if isinstance(prior_research_record, Mapping)
                else None
            ),
            executed_topology=topology,
            branches=[root],
        )
        self._active_result = result
        root.origin_event_id = self._emit(
            "run_started",
            {
                "run_id": run_id,
                "request": payload,
                "selection_mode": "CLIENT_SELECTED",
                "roster_sha256": validated["roster_sha256"],
                "topology": topology,
            },
        )
        for index, url in enumerate(payload.get("seed_urls", [])):
            result.sources.append(
                {
                    "source_id": seed_ids[index],
                    "parent_source_id": None,
                    "discovered_via": None,
                    "kind": "signal" if is_social_url(url) else "lead",
                    "url": canonical_url(url),
                    "title": "Owner-provided seed",
                    "publisher": "",
                    "authority": "social_self_report" if is_social_url(url) else "none",
                    "scope": "about_the_post" if is_social_url(url) else "about_source_content",
                    "observed_at": _utc_now(),
                    "access_state": "observed",
                    "artifact_ref": None,
                    "exact_gap": "Seed must be retrieved and retained before it can support a disposition.",
                    "branch_id": root.branch_id,
                    "origin_event_id": None,
                    "declared_audit_source": True,
                    "declaration_kind": "seed_url",
                    "discovered_by": [],
                }
            )
            source_event_id = self._emit(
                "signal_observed" if is_social_url(url) else "lead_extracted",
                {
                    "source_id": seed_ids[index],
                    "parent_source_id": None,
                    "url": canonical_url(url),
                    "origin": "owner_seed",
                },
            )
            result.sources[-1]["origin_event_id"] = source_event_id

        self._register_local_sources(result, root.branch_id, local_source_bundle)

        non_sub = validated.get("panel_non_substitutability_reason")
        for member in validated["members"]:
            snapshot = self._resolve_roster_snapshot(member)
            if snapshot["content_sha256"] != member["profile_content_sha256"]:
                raise ControllerError(
                    "ROSTER_PROFILE_HASH_MISMATCH",
                    f"{member['profile_id']}@{member['profile_version']} hash does not match roster pin",
                )
            capability = str(snapshot["capability"])
            if capability not in CAPABILITIES:
                raise ControllerError(
                    "ROSTER_PROFILE_CAPABILITY_INVALID",
                    f"{member['profile_id']} capability {capability} is not routable",
                )
            branch_id = _safe_id("branch", f"roster:{member['member_id']}")
            focus = str(member["focus"]).rstrip()
            terminator = "" if focus.endswith((".", "!", "?")) else "."
            child = DynamicBranch(
                branch_id=branch_id,
                parent_branch_id=root.branch_id,
                capability=capability,
                objective=f"{member['mission']} Focus: {focus}{terminator}",
                status="PENDING",
                source_ids=seed_ids + local_ids,
                rationale=(
                    f"Client-selected roster member {member['member_id']} "
                    f"({member['profile_id']}@{member['profile_version']})."
                ),
                why_non_substitutable=non_sub if topology == "PANEL" else None,
                origin_event_id=None,
                idempotency_key=_safe_id(
                    "branch-key", f"{run_id}:roster:{member['member_id']}"
                ),
            )
            child.origin_event_id = self._emit(
                "branch_created",
                {
                    **child.to_dict(),
                    "member_id": member["member_id"],
                    "roster_sha256": validated["roster_sha256"],
                },
            )
            result.branches.append(child)
            result.roster_bindings[branch_id] = deepcopy(dict(member))

        if is_batch_mode(topology):
            synthesis = DynamicBranch(
                branch_id=BATCHES_SYNTHESIS_BRANCH_ID,
                parent_branch_id=root.branch_id,
                capability="DOMAIN_ADJUDICATION",
                objective=(
                    "Reason over every lot's findings: unify agreements and "
                    "name contradictions. Do not concatenate lot summaries."
                ),
                status="PENDING",
                source_ids=seed_ids + local_ids,
                rationale="BATCHES synthesis phase; does not receive lot material.",
                origin_event_id=None,
                idempotency_key=_safe_id("branch-key", f"{run_id}:batches-synthesis"),
            )
            synthesis.origin_event_id = self._emit(
                "branch_created",
                {**synthesis.to_dict(), "role": "synthesis"},
            )
            result.branches.append(synthesis)

        result.route_decisions.append(
            {
                "sequence": 1,
                "mode": topology,
                "branch_ids": [
                    branch.branch_id
                    for branch in result.branches
                    if branch.parent_branch_id == root.branch_id
                ],
                "canonical_mode": topology,
                "reason": result.route_reason,
                "occurred_at": _utc_now(),
                "selection_mode": "CLIENT_SELECTED",
            }
        )
        self._emit("route_decided", result.route_decisions[-1])
        # Keep the synthetic root PENDING until completion so the catalog can
        # insert it legally; execute never schedules it.
        self._checkpoint(result)
        return result

    def _stop_client_selected_root(self, result: ControllerResult) -> None:
        if result.selection_mode != "CLIENT_SELECTED":
            return
        for branch in result.branches:
            if branch.branch_id != ROSTER_ROOT_BRANCH_ID:
                continue
            if branch.status == "PENDING":
                branch.status = "STOPPED"
                branch.stop_reason = (
                    "CLIENT_SELECTED synthetic root; no provider session."
                )
                branch.updated_at = _utc_now()
            return

    def _resolve_roster_snapshot(self, member: Mapping[str, Any]) -> dict[str, Any]:
        profile_id = str(member["profile_id"])
        version = str(member["profile_version"])
        content_sha256 = str(member["profile_content_sha256"])
        if self.profile_lookup is not None:
            try:
                snapshot = self.profile_lookup(profile_id, version, content_sha256)
            except Exception as exc:
                raise ControllerError(
                    "ROSTER_PROFILE_LOOKUP_FAILED",
                    f"could not resolve {profile_id}@{version}: {exc}",
                ) from exc
            return validate_specialist_profile_snapshot(snapshot)
        if self.profile_registry is not None:
            try:
                selected = self.profile_registry.get(profile_id, version)
                snapshot = validate_specialist_profile_snapshot(selected.snapshot)
            except Exception as exc:
                raise ControllerError(
                    "ROSTER_PROFILE_LOOKUP_FAILED",
                    f"registry could not resolve {profile_id}@{version}: {exc}",
                ) from exc
            if snapshot["content_sha256"] != content_sha256:
                raise ControllerError(
                    "ROSTER_PROFILE_HASH_MISMATCH",
                    f"{profile_id}@{version} registry hash does not match roster pin",
                )
            return snapshot
        raise ControllerError(
            "ROSTER_PROFILE_LOOKUP_REQUIRED",
            f"no profile lookup configured for {profile_id}@{version}",
        )

    @staticmethod
    def _attempt_identity_key(
        result: ControllerResult, branch: DynamicBranch, ordinal: int
    ) -> str:
        """Run-scoped on a continuation so ids cannot collide with the parent."""

        if result.prior_research_record is not None:
            return f"{result.run_id}:{branch.branch_id}:{ordinal}"
        return f"{branch.branch_id}:{ordinal}"

    @staticmethod
    def _attempt_id(
        result: ControllerResult, branch: DynamicBranch, ordinal: int
    ) -> str:
        return _safe_id(
            "attempt", ResearchController._attempt_identity_key(result, branch, ordinal)
        )

    @staticmethod
    def _prior_attempt_is_empty_end_turn(
        result: ControllerResult, attempt: DynamicAttempt
    ) -> bool:
        if not attempt.retry_of_attempt_id:
            return False
        previous = next(
            (
                item
                for item in result.attempts
                if item.attempt_id == attempt.retry_of_attempt_id
            ),
            None,
        )
        if previous is None:
            return False
        return _receipt_is_empty_cli_end_turn(previous.receipt)

    def _assigned_off_lot_retry_step(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        receipt: Any,
    ) -> str | None:
        """Retry text when the attempt only fetched URLs outside the lot."""

        audit = getattr(receipt, "assigned_fetch_audit", None)
        if audit is None and isinstance(receipt, Mapping):
            audit = receipt.get("assigned_fetch_audit")
        if not isinstance(audit, Mapping):
            return None
        dropped = [
            str(item) if isinstance(item, str) else str(item.get("url") or "")
            for item in (audit.get("dropped_off_lot") or [])
        ]
        dropped = [item for item in dropped if item]
        if not dropped:
            return None
        if audit.get("kept_in_lot") or audit.get("pagination_continuations"):
            return None
        assigned = [str(item) for item in (audit.get("assigned_urls") or []) if item]
        self._remember_seed_urls(result, branch.branch_id, assigned)
        return assigned_off_lot_retry_instruction(dropped, assigned)

    def _empty_lens_strategy_step(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        receipt: Any,
    ) -> str:
        """In-cap retry text: seed a search, or emit from URLs already retrieved.

        The classifier's bare WebSearch nag is not this text. Issue #184.
        """

        if _tool_receipt_rows(receipt):
            off_lot = self._assigned_off_lot_retry_step(result, branch, receipt)
            if off_lot is not None:
                return off_lot
            plan_tool = self._plan_retry_tool(result, branch)
            called = {row.get("tool_name") for row in _tool_receipt_rows(receipt)}
            if (plan_tool == "XSearch" and "XSearch" not in called) or (
                plan_tool == "parallel" and not {"XSearch", "WebSearch"} <= called
            ):
                return seeded_retry_instruction(self._starter_queries(result, branch), plan_tool)
            self._remember_seed_urls(
                result, branch.branch_id, _result_urls_from_receipt(receipt)
            )
            return EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION
        self._remember_seed_urls(result, branch.branch_id, [])
        opened = [
            item
            for item in result.attempts
            if item.branch_id == branch.branch_id
            and (item.outcome or {}).get("code") not in MCP_INFRA_RETRY_CODES
        ]
        queries = self._starter_queries(result, branch)
        binding = result.roster_bindings.get(branch.branch_id) or {}
        policy = result.request.get("tool_policy")
        allowed = resolve_allowed_native_tools(
            TOOL_CONTRACT_WEB,
            policy if isinstance(policy, Mapping) else None,
            member_id=str(binding["member_id"]) if binding.get("member_id") else None,
        )
        tool = self._plan_retry_tool(result, branch) or retry_search_tool(allowed, self._member_mission(result, branch), queries)
        if len(opened) >= 2 and all(
            _receipt_tool_count(item.receipt) == 0 for item in opened
        ):
            return fresh_session_tool_instruction(queries, tool)
        return seeded_retry_instruction(queries, tool)

    @staticmethod
    def _plan_retry_tool(result: ControllerResult, branch: DynamicBranch) -> str | None:
        binding = result.roster_bindings.get(branch.branch_id) or {}
        member_id = str(binding.get("member_id") or "principal")
        if phase_purpose(branch.branch_id) == "web_followup":
            allowed = resolve_allowed_native_tools(
                TOOL_CONTRACT_WEB, result.request.get("tool_policy"), member_id=member_id,
            )
            permitted = {"WebSearch", "WebFetch"} if allowed is None else set(allowed)
            return next((tool for tool in ("WebSearch", "WebFetch") if tool in permitted), "none")
        resolved = ((result.telemetry.get("search_plan") or {}).get("resolved") or {}).get(member_id) or {}
        mode = resolved.get("effective")
        if mode == "web_first":
            return next(iter(resolved.get("plan_required_tools") or []), "none")
        return "XSearch" if mode == "x_first" else "parallel" if mode == "parallel" else None

    def _new_attempt(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        *,
        retry_of_attempt_id: str | None = None,
        resume_prior_session: bool = False,
    ) -> DynamicAttempt:
        if branch.branch_id == ROSTER_ROOT_BRANCH_ID:
            raise ControllerError(
                "ROSTER_ROOT_NOT_EXECUTABLE",
                "CLIENT_SELECTED synthetic root must never receive a provider session",
            )
        ordinal = 1 + sum(attempt.branch_id == branch.branch_id for attempt in result.attempts)
        attempt_id = self._attempt_id(result, branch, ordinal)
        existing = next(
            (item for item in result.attempts if item.attempt_id == attempt_id),
            None,
        )
        if existing is not None:
            already = (
                f"terminal {existing.status}"
                if existing.status in _ATTEMPT_TERMINAL_STATUSES
                else existing.status
            )
            raise ControllerError(
                "ATTEMPT_ID_COLLISION",
                f"planned {attempt_id} is already {already}; refusing to invoke",
            )
        last_on_branch = next(
            (
                existing
                for existing in reversed(result.attempts)
                if existing.branch_id == branch.branch_id
            ),
            None,
        )
        effective_retry_of = retry_of_attempt_id or (
            last_on_branch.attempt_id
            if last_on_branch is not None
            and self._is_contract_retry_miss(last_on_branch)
            else None
        )
        # Isolation home/config is shared and immutable; only the leader socket
        # is per attempt. Issue #211: every empty-lens retry after the first
        # resumes that session. Reassignment stays on a fresh session.
        # SOURCE_PARENT_MISSING, cancelled, and timeout stay fresh too.
        # Cross-branch ids never mix. LEGACY_DYNAMIC still reuses a live
        # branch session.
        reuse_empty_session = (
            result.selection_mode == "CLIENT_SELECTED"
            and last_on_branch is not None
            and not str(branch.next_possible_step or "").startswith(
                ("Reassigned mission:", "Open a new session.")
            )
            and (
                resume_prior_session
                or (last_on_branch.outcome or {}).get("code") in EMPTY_LENS_RETRY_CODES
                or (last_on_branch.outcome or {}).get("code") == "SEARCH_PLAN_NOT_FOLLOWED"
            )
        )
        branch_session = None
        if (
            result.selection_mode != "CLIENT_SELECTED"
            and last_on_branch is not None
            and last_on_branch.status
            not in {"FAILED", "AMBIGUOUS", "BLOCKED_MODEL_OR_TRACE", "CANCELLED"}
        ):
            branch_session = last_on_branch.session_id
        principal_session = next(
            (
                existing.session_id
                for existing in result.attempts
                if existing.branch_id == "branch:principal"
            ),
            None,
        )
        reuse_legacy_single = (
            result.selection_mode != "CLIENT_SELECTED"
            and result.route_mode == "SINGLE"
            and principal_session is not None
            and branch_session is None
            and last_on_branch is None
        )
        identity_key = self._attempt_identity_key(result, branch, ordinal)
        attempt = DynamicAttempt(
            attempt_id=attempt_id,
            branch_id=branch.branch_id,
            session_id=(
                branch_session
                if branch_session is not None
                else principal_session
                if reuse_legacy_single
                else last_on_branch.session_id
                if reuse_empty_session and last_on_branch is not None
                else str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"research-swarm:{result.run_id}:{branch.branch_id}:{ordinal}",
                    )
                )
            ),
            worker_id=_safe_id("worker", identity_key),
            role=(
                "principal"
                if branch.parent_branch_id is None
                else "synthesis"
                if branch.branch_id == BATCHES_SYNTHESIS_BRANCH_ID
                else "batch"
                if is_batch_mode(result.route_mode)
                else "panel"
                if result.route_mode == "PANEL"
                else "principal"
            ),
            topology_mode=result.route_mode,
            retry_of_attempt_id=effective_retry_of,
            idempotency_key=_safe_id("attempt-key", f"{result.run_id}:{branch.branch_id}:{ordinal}"),
        )
        self._bind_professional_profile(result, branch, attempt)
        if branch.status != "RUNNING":
            branch.status = "LEASED"
        branch.updated_at = _utc_now()
        branch.physical_attempts += 1
        result.attempts.append(attempt)
        if str(branch.next_possible_step or "").startswith("Reassigned mission:"):
            result.telemetry.setdefault("reassignment_attempt_by_branch", {})[
                branch.branch_id
            ] = attempt.attempt_id
        return attempt

    def _bind_professional_profile(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
    ) -> None:
        """Bind an archived method to a physical attempt when required.

        ``CLIENT_SELECTED`` binds the exact roster-pinned snapshot.
        Legacy PANEL may still auto-select a registry match by capability.
        """

        if branch.branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            return
        if phase_purpose(branch.branch_id) == "web_followup":
            if (result.roster_bindings.get(branch.branch_id) or {}).get("profile_id"):
                self._bind_roster_profile(result, branch, attempt)
            return
        if result.selection_mode == "CLIENT_SELECTED":
            self._bind_roster_profile(result, branch, attempt)
            return
        if (
            result.route_mode != "PANEL"
            or branch.parent_branch_id is None
            or self.profile_registry is None
        ):
            return
        domain = self._profile_domain(result.request, branch)
        available_inputs = self._profile_available_inputs(result, branch)
        try:
            selected = self.profile_registry.select(
                branch.capability,
                domain,
                required_tools=tuple(sorted(WEB_TOOLS)),
                required_inputs=available_inputs,
            )
        except Exception as exc:
            raise ControllerError(
                "SPECIALIST_PROFILE_SELECTION_FAILED",
                f"registry could not safely select for {branch.branch_id}: {exc}",
            ) from exc
        if selected is None:
            return
        try:
            snapshot = validate_specialist_profile_snapshot(selected.snapshot)
        except Exception as exc:
            raise ControllerError(
                "SPECIALIST_PROFILE_INVALID",
                f"selected profile for {branch.branch_id} is invalid: {exc}",
            ) from exc
        if snapshot["capability"] != branch.capability:
            raise ControllerError(
                "SPECIALIST_PROFILE_CAPABILITY_MISMATCH",
                f"profile {snapshot['capability']} cannot execute {branch.capability}",
            )
        unsupported_tools = set(snapshot["required_tools"]) - set(WEB_TOOLS)
        if unsupported_tools:
            raise ControllerError(
                "SPECIALIST_PROFILE_TOOL_MISMATCH",
                "profile requires forbidden tools: " + ", ".join(sorted(unsupported_tools)),
            )
        unavailable_inputs = set(snapshot["required_inputs"]) - set(available_inputs)
        if unavailable_inputs:
            raise ControllerError(
                "SPECIALIST_PROFILE_INPUT_MISMATCH",
                "profile requires unavailable inputs: "
                + ", ".join(sorted(unavailable_inputs)),
            )
        if self.profile_selection_sink is None:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_REQUIRED",
                "a selected professional profile must be archived before invocation",
            )
        reason = (
            f"profile {snapshot['profile_id']}@"
            f"{snapshot['version']} matches PANEL capability {branch.capability} and the "
            "provider WebSearch/WebFetch envelope."
        )
        try:
            expected_ref = validate_profile_ref(selected.profile_ref(reason))
            archived = self.profile_selection_sink(
                result.run_id,
                branch.branch_id,
                attempt.attempt_id,
                snapshot,
                reason,
            )
        except Exception as exc:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_FAILED",
                f"profile selection could not be sealed for {attempt.attempt_id}: {exc}",
            ) from exc
        self._commit_profile_binding(
            result,
            branch,
            attempt,
            snapshot=snapshot,
            expected_ref=expected_ref,
            archived=archived,
        )

    def _bind_roster_profile(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
    ) -> None:
        member = result.roster_bindings.get(branch.branch_id)
        if member is None:
            raise ControllerError(
                "ROSTER_BINDING_MISSING",
                f"no CLIENT_SELECTED binding for {branch.branch_id}",
            )
        snapshot = self._resolve_roster_snapshot(member)
        if snapshot["content_sha256"] != member["profile_content_sha256"]:
            raise ControllerError(
                "ROSTER_PROFILE_HASH_MISMATCH",
                f"{member['profile_id']}@{member['profile_version']} hash does not match roster pin",
            )
        if snapshot["capability"] != branch.capability:
            raise ControllerError(
                "SPECIALIST_PROFILE_CAPABILITY_MISMATCH",
                f"profile {snapshot['capability']} cannot execute {branch.capability}",
            )
        unsupported_tools = set(snapshot["required_tools"]) - set(WEB_TOOLS)
        if unsupported_tools:
            raise ControllerError(
                "SPECIALIST_PROFILE_TOOL_MISMATCH",
                "profile requires forbidden tools: " + ", ".join(sorted(unsupported_tools)),
            )
        if self.profile_selection_sink is None:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_REQUIRED",
                "a CLIENT_SELECTED roster profile must be archived before invocation",
            )
        reason = (
            f"CLIENT_SELECTED roster member {member['member_id']} pinned "
            f"profile {snapshot['profile_id']}@"
            f"{snapshot['version']} ({snapshot['content_sha256']})."
        )
        expected_ref = validate_profile_ref(
            {
                "profile_id": snapshot["profile_id"],
                "version": snapshot["version"],
                "content_sha256": snapshot["content_sha256"],
                "selection_reason": reason,
                **(
                    {"human_review_required": True}
                    if snapshot.get("human_review_required") is True
                    else {}
                ),
            }
        )
        try:
            archived = self.profile_selection_sink(
                result.run_id,
                branch.branch_id,
                attempt.attempt_id,
                snapshot,
                reason,
            )
        except Exception as exc:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_FAILED",
                f"roster profile could not be sealed for {attempt.attempt_id}: {exc}",
            ) from exc
        self._commit_profile_binding(
            result,
            branch,
            attempt,
            snapshot=snapshot,
            expected_ref=expected_ref,
            archived=archived,
        )

    def _commit_profile_binding(
        self,
        result: ControllerResult,
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        *,
        snapshot: Mapping[str, Any],
        expected_ref: Mapping[str, Any],
        archived: Any,
    ) -> None:
        if not isinstance(archived, Mapping):
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                "profile selection sink did not return a receipt",
            )
        try:
            profile_ref = validate_profile_ref(archived.get("profile_ref", {}))
        except Exception as exc:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                f"archived profile_ref is invalid: {exc}",
            ) from exc
        if profile_ref != expected_ref:
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                "archived profile_ref differs from the selected snapshot",
            )
        snapshot_artifact = self._profile_artifact(
            archived.get("snapshot_artifact"), "snapshot_artifact"
        )
        selection_artifact = self._profile_artifact(
            archived.get("selection_artifact"), "selection_artifact"
        )
        method = {
            key: deepcopy(snapshot[key])
            for key in (
                "domain",
                "capability",
                "mission",
                "verifiable_deliverables",
                "method_checklist",
                "source_hierarchy",
                "limits",
                "contraindications",
                "stop_rules",
            )
        }
        selection_record = {
            "attempt_id": attempt.attempt_id,
            "branch_id": branch.branch_id,
            "profile_ref": profile_ref,
            "specialist_method": method,
            "snapshot_artifact": snapshot_artifact,
            "selection_artifact": selection_artifact,
        }
        if any(
            current.get("attempt_id") == attempt.attempt_id
            and current != selection_record
            for current in result.profile_selections
        ):
            raise ControllerError(
                "SPECIALIST_PROFILE_SELECTION_DRIFT",
                f"profile binding changed for {attempt.attempt_id}",
            )
        if not any(
            current.get("attempt_id") == attempt.attempt_id
            for current in result.profile_selections
        ):
            result.profile_selections.append(selection_record)
        attempt.role = "professional"
        attempt.profile_ref = dict(profile_ref)
        # Issue #270: roster delivery checks these against the calls each lens made.
        required = sorted(str(name) for name in snapshot.get("required_tools") or ())
        if required and phase_purpose(branch.branch_id) == "discovery":
            result.telemetry.setdefault("required_tools_by_branch", {})[branch.branch_id] = required
        self._emit(
            "profile_bound",
            {
                "branch_id": branch.branch_id,
                "attempt_id": attempt.attempt_id,
                "profile_ref": profile_ref,
                "snapshot_artifact_id": snapshot_artifact.get("artifact_id"),
                "selection_artifact_id": selection_artifact.get("artifact_id"),
            },
        )

    @staticmethod
    def _profile_domain(request: Mapping[str, Any], branch: DynamicBranch) -> str:
        parts = [
            str(request.get("question", "")).strip(),
            str(request.get("deliverable", "")).strip(),
            branch.objective.strip(),
        ]
        return "\n".join(part for part in parts if part) or "*"

    @staticmethod
    def _profile_available_inputs(
        result: ControllerResult,
        branch: DynamicBranch,
    ) -> tuple[str, ...]:
        """Return only stable input contracts proven present for this branch."""

        if branch.root_claim_id is None:
            return ()
        if not any(
            str(claim.get("claim_id")) == branch.root_claim_id
            for claim in result.claims
        ):
            raise ControllerError(
                "SPECIALIST_PROFILE_INPUT_INVALID",
                f"branch {branch.branch_id} references missing root claim {branch.root_claim_id}",
            )
        return ("root claim",)

    @staticmethod
    def _provider_context(provider: Provider) -> tuple[str, bool]:
        name = type(provider).__name__
        if name == "GrokCLIProvider":
            return "grok_cli_live", False
        if name == "ScriptedProvider":
            return "scripted_fixture", True
        # An injected implementation is never represented as the live Grok
        # provider without an explicit controller binding from the service.
        return "injected_controlled", True

    @staticmethod
    def _profile_artifact(value: Any, field_name: str) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                f"{field_name} is missing from the archive receipt",
            )
        artifact = deepcopy(dict(value))
        path = artifact.get("relative_path", artifact.get("path"))
        digest = artifact.get("sha256")
        if not isinstance(path, str) or not path.strip():
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                f"{field_name} has no stable path",
            )
        if not isinstance(digest, str) or len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ControllerError(
                "SPECIALIST_PROFILE_ARCHIVE_MISMATCH",
                f"{field_name} has no valid SHA-256",
            )
        return artifact

    @staticmethod
    def _profile_selection_for_attempt(
        result: ControllerResult, attempt: DynamicAttempt
    ) -> dict[str, Any] | None:
        selected = [
            item
            for item in result.profile_selections
            if item.get("attempt_id") == attempt.attempt_id
        ]
        if len(selected) > 1:
            raise ControllerError(
                "SPECIALIST_PROFILE_SELECTION_DRIFT",
                f"multiple profile bindings exist for {attempt.attempt_id}",
            )
        if attempt.role == "professional" and not selected:
            raise ControllerError(
                "SPECIALIST_PROFILE_BINDING_MISSING",
                f"professional attempt {attempt.attempt_id} lacks its archived method",
            )
        if selected and attempt.profile_ref != selected[0].get("profile_ref"):
            raise ControllerError(
                "SPECIALIST_PROFILE_BINDING_MISMATCH",
                f"attempt {attempt.attempt_id} profile_ref differs from its selection receipt",
            )
        return selected[0] if selected else None

    @staticmethod
    def _roster_panel_finishes_with_notes(result: ControllerResult) -> bool:
        """A client-chosen poster mode must not freeze the run to ask the owner.

        SINGLE, BATCHES, and PANEL all deliver the report. Unknowns belong at
        the end as notes. Adaptive LEGACY_DYNAMIC still waits: that remains
        the access-gate for runs without a client roster.
        """

        return result.selection_mode == "CLIENT_SELECTED"

    @staticmethod
    def _terminal_branch_status(
        output: Mapping[str, Any],
        result: ControllerResult,
        branch: DynamicBranch,
    ) -> str:
        has_material = any(
            source.get("branch_id") == branch.branch_id
            and source.get("kind") in {"material", "corroborating", "contradictory"}
            and source.get("access_state") == "retrieved"
            for source in result.sources
        )
        has_claim = any(claim.get("owner_branch_id") == branch.branch_id for claim in result.claims)
        blocked_only = bool(output.get("sources")) and all(
            source.get("access_state") == "inaccessible" for source in output["sources"]
        )
        failed_only = bool(output.get("coverage")) and all(
            item.get("state")
            in {"inaccessible", "failed", "excluded", "duplicate", "drift"}
            for item in output["coverage"]
        )
        if not has_material and not has_claim and (blocked_only or failed_only or not output.get("branch_proposals")):
            return "STOPPED"
        return "MERGED"

    @staticmethod
    def _coverage_item(
        *,
        item_id: str,
        state: str,
        reason: str,
        url: str | None,
        origin_source_id: str | None,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        row = {
            "item_id": item_id,
            "state": state,
            "reason": reason,
            "url": url,
            "origin_source_id": origin_source_id,
        }
        if branch_id:
            row["branch_id"] = branch_id
        return row

    def _trace_dir(self) -> Path | None:
        if self.retention is None:
            return None
        path = self.retention.root / "provider"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _merge_artifacts(
        self,
        artifacts: tuple[Any, ...],
        result: ControllerResult,
        retained_index: dict[str, dict[str, Any]],
        *,
        branch_id: str | None = None,
    ) -> None:
        if not artifacts:
            return
        if self.retention is None:
            result.warnings.append("Provider returned source bytes but no retention store was configured.")
            return
        for artifact in artifacts:
            incoming_sha = hashlib.sha256(artifact.raw_bytes).hexdigest()
            existing = retained_index.get(artifact.source_id)
            if existing is not None and incoming_sha == existing.get("raw_sha256"):
                result.coverage.append(
                    self._coverage_item(
                        item_id=(
                            f"{artifact.source_id}:call:"
                            f"{artifact.tool_call_id or incoming_sha[:12]}"
                        ),
                        state="duplicate",
                        reason=(
                            "Same source_id and identical bytes; extra fetch "
                            "converged instead of aborting the merge."
                        ),
                        url=artifact.url,
                        origin_source_id=artifact.source_id,
                        branch_id=branch_id,
                    )
                )
                continue
            to_retain = artifact
            drifted_from = None
            if existing is not None:
                drifted_from = artifact.source_id
                to_retain = replace(
                    artifact,
                    source_id=f"{artifact.source_id}:drift:{incoming_sha[:12]}",
                )
            try:
                retained = self.retention.retain(to_retain)
            except RetentionError as exc:
                # One non-UTF-8 HTML page must not abort a multi-specialist panel;
                # claims that needed those bytes stay without retained support.
                if getattr(exc, "code", None) in {
                    "UNSUPPORTED_ENCODING",
                    "CANONICAL_TEXT_EMPTY",
                    "UNSUPPORTED_MEDIA_TYPE",
                    "PDF_EXTRACTION_FAILED",
                }:
                    result.warnings.append(
                        f"Skipped unretainable artifact {to_retain.source_id}: {exc}"
                    )
                    continue
                raise
            value = retained.to_dict()
            if drifted_from is not None:
                value["version_of_source_id"] = drifted_from
                result.coverage.append(
                    self._coverage_item(
                        item_id=retained.source_id,
                        state="drift",
                        reason=(
                            f"Same source_id {drifted_from} with different bytes; "
                            "kept as a version instead of aborting the run."
                        ),
                        url=artifact.url,
                        origin_source_id=drifted_from,
                        branch_id=branch_id,
                    )
                )
                result.warnings.append(
                    f"Recorded byte drift for {drifted_from} as {retained.source_id}."
                )
            current = retained_index.get(retained.source_id)
            if current is not None:
                if current.get("raw_sha256") == value.get("raw_sha256"):
                    continue
                result.warnings.append(
                    f"Dropped a second retain of {retained.source_id} after drift."
                )
                continue
            retained_index[retained.source_id] = value
            result.retained_artifacts.append(value)

    def _merge_sources(
        self,
        sources: tuple[dict[str, Any], ...],
        branch: DynamicBranch,
        result: ControllerResult,
        source_index: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        snapshot_sources = deepcopy(result.sources)
        snapshot_aliases = deepcopy(result.source_aliases)
        snapshot_coverage = deepcopy(result.coverage)
        snapshot_warnings = list(result.warnings)
        snapshot_evidence = deepcopy(result.evidence)
        snapshot_journal_len = len(result.journal_events)

        def _restore_source_merge() -> None:
            result.sources[:] = snapshot_sources
            result.source_aliases.clear()
            result.source_aliases.update(snapshot_aliases)
            result.coverage[:] = snapshot_coverage
            result.warnings[:] = snapshot_warnings
            result.evidence[:] = snapshot_evidence
            del result.journal_events[snapshot_journal_len:]
            source_index.clear()
            source_index.update(
                {item["source_id"]: item for item in result.sources}
            )

        added: list[dict[str, Any]] = []
        batch_ids = {str(item["source_id"]) for item in sources}
        try:
            added = self._merge_sources_apply(
                sources,
                branch,
                result,
                source_index,
                batch_ids,
            )
            rewritten = [
                item["source_id"]
                for item in result.sources
                if any(
                    prior["source_id"] == item["source_id"]
                    and prior.get("parent_source_id") != item.get("parent_source_id")
                    for prior in snapshot_sources
                )
            ]
            roots = [item["source_id"] for item in added] + rewritten
            if roots:
                self._validate_source_graph(
                    source_index, result.source_aliases, roots=roots
                )
        except ControllerError:
            # A rejected batch must not leave the nodes it appended. A later
            # lens retry copies result.sources into its prompt and cites those
            # ids; the parent then exists only on the failed attempt (#238).
            _restore_source_merge()
            raise
        return added

    def _merge_sources_apply(
        self,
        sources: tuple[dict[str, Any], ...],
        branch: DynamicBranch,
        result: ControllerResult,
        source_index: dict[str, dict[str, Any]],
        batch_ids: set[str],
    ) -> list[dict[str, Any]]:
        added: list[dict[str, Any]] = []
        member_id = _member_id_for_branch(result, branch)
        for proposed in sources:
            source_id = str(proposed["source_id"])
            parent = proposed.get("parent_source_id")
            raw_parent = str(parent) if parent else None
            parent_id = self._source_ref(result, parent) if parent else None
            # Worker outputs may list a child before its parent in the same
            # attempt; graph validation still runs after the full batch merge.
            # Follow aliases to the surviving registered node even when an
            # intermediate id is still in source_index (stale seed, prior
            # snapshot). A parent already aliased onto a registered same-run
            # source is legitimate cross-branch lineage, not a missing node.
            if parent_id is not None:
                resolved = canonical_registered_source_id(
                    source_index, result.source_aliases, parent_id
                )
                if resolved is not None:
                    parent_id = resolved
                elif (
                    parent_id not in source_index
                    and parent_id not in batch_ids
                ):
                    if is_invented_seed_label(parent_id):
                        parent_id = None
                    else:
                        raise ControllerError(
                            "SOURCE_PARENT_MISSING",
                            f"{source_id} references {parent_id}",
                        )
            if parent_id == source_id and raw_parent != source_id:
                parent_id = None
            url = canonical_url(proposed["url"]) if proposed.get("url") else None
            retained = next(
                (
                    item
                    for item in result.retained_artifacts
                    if item["source_id"] == proposed["source_id"]
                ),
                None,
            )
            duplicate = next(
                (
                    existing
                    for existing in source_index.values()
                    if url is not None and existing.get("url") == url
                ),
                None,
            )
            duplicate = source_index.get(source_id) or duplicate
            if (
                duplicate is not None
                and duplicate.get("source_id") == source_id
                and duplicate.get("declaration_kind") == "local_source"
            ):
                # The embedded source is already host-retained and verified.
                # A worker may repeat its known ID to cite it, but must not
                # create a shadow node or downgrade/overwrite its provenance.
                continue
            version_of_source_id: str | None = None
            content_duplicate = None
            if retained is not None:
                separate_host_web_origin = (
                    phase_purpose(branch.branch_id) == "web_followup"
                    and origin_for_source(proposed) == "web"
                    and proposed["kind"] in {"material", "corroborating", "contradictory"}
                    and proposed["authority"] in {"primary_publisher", "primary_repository"}
                    and proposed["scope"] == "about_the_world"
                    and retained.get("trace_verified") is True
                    and retained.get("raw_http_response_verified") is True
                    and canonical_url(retained["url"]) == url
                )
                content_duplicate = next(
                    (
                        existing
                        for existing in source_index.values()
                        if existing.get("artifact_ref")
                        and existing["artifact_ref"].get("sha256")
                        == retained["canonical_sha256"]
                        and not (separate_host_web_origin and origin_for_source(existing) == "x")
                    ),
                    None,
                )
            if (
                duplicate is not None
                and retained is not None
                and duplicate.get("artifact_ref")
                and duplicate["artifact_ref"].get("sha256")
                != retained["canonical_sha256"]
            ):
                version_of_source_id = duplicate["source_id"]
                result.warnings.append(
                    f"Canonical URL {url} returned changed retained content; preserved as a new version."
                )
                duplicate = content_duplicate
            elif duplicate is not None and content_duplicate is not None:
                duplicate = content_duplicate
            else:
                duplicate = duplicate or content_duplicate
            if duplicate is not None:
                _record_discovered_by(duplicate, member_id)
                if source_id != duplicate["source_id"]:
                    result.source_aliases[source_id] = duplicate["source_id"]
                if (
                    proposed.get("access_state") == "inaccessible"
                    and duplicate.get("declared_audit_source") is True
                    and duplicate.get("access_state") != "retrieved"
                ):
                    duplicate["access_state"] = "inaccessible"
                    duplicate["exact_gap"] = proposed.get("exact_gap") or (
                        "The declared audit source could not be retrieved."
                    )
                    duplicate["observed_at"] = proposed.get("observed_at")
                    self._emit(
                        "declared_source_inaccessible",
                        {
                            "source_id": duplicate["source_id"],
                            "provider_source_id": proposed["source_id"],
                            "url": duplicate.get("url"),
                            "exact_gap": duplicate["exact_gap"],
                        },
                    )
                if (
                    retained is not None
                    and proposed["kind"] in {"material", "corroborating", "contradictory"}
                    and not (phase_purpose(branch.branch_id) == "web_followup"
                             and origin_for_source(duplicate) == "x")
                ):
                    duplicate.update(
                        {
                            "kind": proposed["kind"],
                            "access_state": "retrieved",
                            "title": proposed["title"],
                            "publisher": proposed["publisher"],
                            "authority": proposed["authority"],
                            "scope": proposed["scope"],
                            "observed_at": proposed["observed_at"],
                            "exact_gap": proposed.get("exact_gap"),
                            "artifact_ref": {
                                "path": retained["canonical_path"],
                                "sha256": retained["canonical_sha256"],
                            },
                            "origin_bytes_verified": bool(
                                retained.get("raw_http_response_verified")
                            ),
                            "payload_kind": retained.get("payload_kind"),
                            "observed_urls": sorted(
                                set(duplicate.get("observed_urls", [duplicate.get("url")]))
                                | {url}
                            ),
                        }
                    )
                    for packet in result.evidence:
                        if packet.get("source_id") == duplicate["source_id"]:
                            packet["authority"] = duplicate["authority"]
                            packet["scope"] = duplicate["scope"]
                            packet["retrieved"] = True
                    self._emit(
                        "source_retrieved",
                        {
                            "source_id": duplicate["source_id"],
                            "provider_source_id": proposed["source_id"],
                            "artifact": duplicate["artifact_ref"],
                            "promotion": "canonical_url_alias_upgrade",
                        },
                    )
                    added.append(duplicate)
                    if content_duplicate is not None and content_duplicate is not duplicate:
                        raise ControllerError("CONTENT_DEDUPE_INVARIANT", source_id)
                    if content_duplicate is not None:
                        # A mirror with identical retained content aliases the
                        # first material node; preserve the observed URL while
                        # avoiding a second semantic source.
                        prior_url_node = next(
                            (
                                item
                                for item in result.sources
                                if item is not duplicate and item.get("url") == url
                            ),
                            None,
                        )
                        if prior_url_node is not None:
                            for item in prior_url_node.get("discovered_by") or []:
                                if isinstance(item, str) and item:
                                    _record_discovered_by(duplicate, item)
                            result.sources.remove(prior_url_node)
                            source_index.pop(prior_url_node["source_id"], None)
                            result.source_aliases[prior_url_node["source_id"]] = duplicate["source_id"]
                    continue
                if not any(
                    row.get("item_id") == proposed["source_id"]
                    and row.get("state") == "duplicate"
                    for row in result.coverage
                ):
                    result.coverage.append(
                        {
                            "item_id": str(proposed["source_id"]),
                            "state": "duplicate",
                            "reason": f"Canonical URL already represented by {duplicate['source_id']}.",
                        }
                    )
                continue
            kind = proposed["kind"]
            access_state = proposed["access_state"]
            if kind in {"material", "corroborating", "contradictory"}:
                if retained is None:
                    kind = "lead"
                    access_state = "proposed"
                else:
                    access_state = "retrieved"
            source = {
                **deepcopy(proposed),
                "source_id": source_id,
                "parent_source_id": parent_id,
                "discovered_via": None,
                "url": url,
                "kind": kind,
                "access_state": access_state,
                "artifact_ref": (
                    {
                        "path": retained["canonical_path"],
                        "sha256": retained["canonical_sha256"],
                    }
                    if retained is not None
                    else None
                ),
                "origin_bytes_verified": bool(
                    retained and retained.get("raw_http_response_verified")
                ),
                "payload_kind": retained.get("payload_kind") if retained else None,
                "branch_id": branch.branch_id,
                "origin_event_id": None,
                "observed_urls": [url] if url else [],
                "version_of_source_id": version_of_source_id,
                "discovered_by": [member_id] if member_id else [],
            }
            if source["kind"] in {"signal", "lead", "echo"} and not source.get("exact_gap"):
                source["exact_gap"] = "Source is discovery lineage, not retained decision material."
            source_index[source_id] = source
            result.sources.append(source)
            added.append(source)
            event_type = {
                "signal": "signal_observed",
                "lead": "lead_extracted",
                "material": "source_retrieved",
                "corroborating": "source_retrieved",
                "contradictory": "source_retrieved",
                "echo": "signal_observed",
            }[source["kind"]]
            source["origin_event_id"] = self._emit(
                event_type,
                {
                    "source_id": source_id,
                    "parent_source_id": parent_id,
                    "url": url,
                    "branch_id": branch.branch_id,
                },
            )
        rewrite_registered_parent_ids(
            result.sources, source_index, result.source_aliases
        )
        bind_discovered_via(
            result.sources, result.source_aliases, result.journal_events
        )
        return added

    @staticmethod
    def _source_ref(result: ControllerResult, raw_source_id: object) -> str:
        normalised = _safe_id("source", str(raw_source_id))
        return result.source_aliases.get(normalised, normalised)

    def _merge_claims(
        self,
        claims: tuple[dict[str, Any], ...],
        branch: DynamicBranch,
        result: ControllerResult,
        claim_index: dict[str, dict[str, Any]],
        source_index: dict[str, dict[str, Any]],
        retained_index: dict[str, dict[str, Any]],
    ) -> None:
        for proposed in claims:
            claim_id = _safe_id("claim", str(proposed["claim_id"]))
            if claim_id in claim_index:
                if claim_index[claim_id]["text"] != proposed["text"]:
                    raise ControllerError("CLAIM_ID_COLLISION", claim_id)
            else:
                parent = proposed.get("parent_claim_id")
                parent_id = _safe_id("claim", str(parent)) if parent else None
                if parent_id is not None and parent_id not in claim_index:
                    result.warnings.append(
                        f"CLAIM_PARENT_MISSING: {parent_id} "
                        f"(cleared parent link on {claim_id})"
                    )
                    result.cleared_parent_links.append(
                        {
                            "claim_id": claim_id,
                            "parent_claim_id": parent_id,
                            "branch_id": branch.branch_id,
                        }
                    )
                    parent_id = None
                claim = {
                    "claim_id": claim_id,
                    "parent_claim_id": parent_id,
                    "text": proposed["text"],
                    "claim_type": proposed["claim_type"],
                    "is_atomic": True,
                    "temporal_scope": proposed["temporal_state"],
                    "owner_branch_id": branch.branch_id,
                }
                claim_index[claim_id] = claim
                result.claims.append(claim)
            raw_source_id = proposed.get("source_id")
            source_id = self._source_ref(result, raw_source_id) if raw_source_id else None
            source = source_index.get(source_id) if source_id else None
            if source is None:
                packet = self._insufficient_evidence(claim_id, source_id, proposed)
                if not any(row["evidence_id"] == packet["evidence_id"] for row in result.evidence):
                    result.evidence.append(packet)
                    self._append_ledger_revision(result, claim_id)
                continue
            citation = None
            exact = False
            retained_dict = retained_index.get(str(raw_source_id))
            if (
                self.retention is not None
                and retained_dict is not None
                and isinstance(proposed.get("quote"), str)
                and proposed["quote"]
            ):
                retained = RetainedArtifact(**retained_dict)
                try:
                    citation = self.retention.verify_citation(
                        retained,
                        quote=proposed["quote"],
                        locator=proposed.get("locator"),
                    )
                    citation["source_id"] = source_id
                    exact = True
                except RetentionError:
                    citation = None
            disposition = disposition_for(
                proposed["relation"],
                source=source,
                citation_exact=bool(
                    exact
                    and proposed.get("source_says") is True
                    and proposed.get("evidence_supports") is True
                ),
                actionable_gap=bool(proposed.get("actionable_gap")),
            )
            evidence_identity = json.dumps(
                {
                    "claim": claim_id,
                    "source": source_id,
                    "relation": proposed["relation"],
                    "quote": proposed.get("quote"),
                    "branch": branch.branch_id,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            evidence_id = _safe_id(
                "evidence", hashlib.sha256(evidence_identity.encode()).hexdigest()[:24]
            )
            packet = {
                    "evidence_id": evidence_id,
                    "claim_id": claim_id,
                    "source_id": source_id,
                    "evidence_relation": proposed["relation"],
                    "authority": source["authority"],
                    "scope": source["scope"],
                    "temporal_state": proposed["temporal_state"],
                    "retrieved": source["access_state"] == "retrieved",
                    "source_says": True if exact and proposed.get("source_says") is True else None,
                    "evidence_supports": (
                        proposed.get("evidence_supports") if exact else None
                    ),
                    "citation": citation,
                    "counterevidence_source_ids": [],
                    "exact_gap": None if disposition in {"adopt", "reject"} else (
                        proposed.get("exact_gap")
                        or "The proposed evidence was not exactly verified against retained material."
                    ),
                    "source_contract": "dynamic-worker-output.v1",
                    "disposition": disposition,
                    "owner_branch_id": branch.branch_id,
                    "semantic_rationale": proposed.get("semantic_rationale"),
                    "limitation_scope": proposed.get("limitation_scope"),
                }
            from .contracts.eligibility import apply_packet_eligibility

            apply_packet_eligibility(packet, source)
            if phase_purpose(branch.branch_id) == "web_followup":
                from .contracts.eligibility import packet_supports_adopt, packet_supports_reject
                eligible = (packet_supports_adopt(packet, source) if proposed["relation"] == "supports"
                            else packet_supports_reject(packet, source) if proposed["relation"] == "contradicts" else None)
                if eligible is not None and (not eligible.eligible or origin_for_source(source) != "web"
                                             or not source_may_support_world_claim(source)):
                    # Keep the worker's raw claim/quote in attempt_outputs. An
                    # ineligible primary-web packet is context, not support or
                    # refutation of the whitelisted material target.
                    packet["evidence_relation"] = "not_observed"
                    packet["disposition"] = "followup_required"
                    packet["exact_gap"] = packet.get("exact_gap") or eligible.reason or "Primary web authority is not established."
            if not any(row["evidence_id"] == evidence_id for row in result.evidence):
                result.evidence.append(packet)
                self._link_counterevidence(result, packet)
                self._append_ledger_revision(result, claim_id)
        apply_proposition_identity(result)

    def _insufficient_evidence(
        self,
        claim_id: str,
        source_id: str | None,
        proposed: Mapping[str, Any],
    ) -> dict[str, Any]:
        return {
            "evidence_id": _safe_id(
                "evidence",
                hashlib.sha256(
                    f"{claim_id}|{source_id}|not_observed".encode()
                ).hexdigest()[:24],
            ),
            "claim_id": claim_id,
            "source_id": source_id,
            "evidence_relation": "not_observed",
            "authority": "none",
            "scope": "about_the_world",
            "temporal_state": proposed["temporal_state"],
            "retrieved": False,
            "source_says": None,
            "evidence_supports": None,
            "citation": None,
            "counterevidence_source_ids": [],
            "exact_gap": proposed.get("exact_gap") or "No retained source is bound to this claim.",
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "followup_required" if proposed.get("actionable_gap") else "unknown",
        }

    @staticmethod
    def _link_counterevidence(
        result: ControllerResult, packet: dict[str, Any]
    ) -> None:
        opposite = {
            "supports": "contradicts",
            "contradicts": "supports",
        }.get(packet["evidence_relation"])
        if opposite is None:
            return
        for existing in result.evidence:
            if (
                existing["claim_id"] == packet["claim_id"]
                and existing["evidence_relation"] == opposite
            ):
                packet["counterevidence_source_ids"] = sorted(
                    set(packet["counterevidence_source_ids"])
                    | {existing["source_id"]}
                )
                existing["counterevidence_source_ids"] = sorted(
                    set(existing["counterevidence_source_ids"])
                    | {packet["source_id"]}
                )

    def _append_ledger_revision(self, result: ControllerResult, claim_id: str) -> None:
        event = append_ledger_revision(result, claim_id)
        if event is not None:
            self._emit("ledger_revised", event)

    def _project_absence_ledger(self, result: ControllerResult) -> None:
        """Republish each absence with the sources it was actually bounded to.

        Recomputed rather than appended: an absence's bound widens as more
        sources are read, so the projection must follow the ledger instead of
        freezing the first reading.
        """

        ledger = bounded_absence_claims(
            claims=result.claims,
            evidence=result.evidence,
            sources=result.sources,
        )
        if result.selection_mode == "CLIENT_SELECTED":
            existing = {row.get("claim_id") for row in ledger}
            for row in self._genuine_empty_absence_rows(result):
                if row["claim_id"] not in existing:
                    ledger.append(row)
                    existing.add(row["claim_id"])
        existing = {row.get("claim_id") for row in ledger}
        for row in result.cleared_parent_links:
            claim_id = str(row.get("claim_id") or "")
            parent_id = row.get("parent_claim_id")
            absence_id = _safe_id("absence", f"cleared-parent:{claim_id}")
            if absence_id in existing:
                continue
            ledger.append(
                {
                    "claim_id": absence_id,
                    "claim_text": (
                        f"CLAIM_PARENT_MISSING: {parent_id} was not on the "
                        f"ledger; the parent link on {claim_id} was cleared."
                    ),
                    "dispositions": ["not_observed"],
                    "checked_sources": [],
                    "bound": (
                        "This absence is bounded to the uncleared parent "
                        "citation; it is not a global negative."
                    ),
                }
            )
            existing.add(absence_id)
        result.absence_ledger = ledger

    def _genuine_empty_absence_rows(self, result: ControllerResult) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for attempt in result.attempts:
            if attempt.status != "COMPLETED":
                continue
            output = result.attempt_outputs.get(attempt.attempt_id) or {}
            if output.get("sources") or output.get("claims"):
                continue
            if _receipt_tool_count(attempt.receipt) <= 0:
                continue
            rows.append(
                {
                    "claim_id": _safe_id("absence", f"genuine-empty:{attempt.branch_id}"),
                    "claim_text": "This lens used tools and found no sources.",
                    "dispositions": ["not_observed"],
                    "checked_sources": [],
                    "bound": (
                        "This absence is bounded to the 0 source(s) listed here; "
                        "it is not a global negative."
                    ),
                }
            )
        return rows

    def _challenge_thin_searches(self, result: ControllerResult) -> None:
        """Name unresolved claims that only ever asked one publisher.

        Never blocks and never changes a disposition: it separates "nobody
        documented this" from "we only read one party's pages", which the
        run's own prose cannot be trusted to distinguish.
        """

        known = {row["claim_id"] for row in result.search_breadth_challenges}
        for challenge in unresolved_claim_search_breadth(
            claims=result.claims,
            evidence=result.evidence,
            sources=result.sources,
        ):
            if challenge["claim_id"] in known:
                continue
            result.search_breadth_challenges.append(challenge)
            known.add(challenge["claim_id"])
            self._emit("search_breadth_challenged", challenge)

    def _merge_gaps(
        self,
        gaps: tuple[dict[str, Any], ...],
        branch: DynamicBranch,
        attempt: DynamicAttempt,
        result: ControllerResult,
        claim_index: dict[str, dict[str, Any]],
        source_index: dict[str, dict[str, Any]],
    ) -> list[PendingInputRequest]:
        existing = {item["followup_id"] for item in result.followups}
        existing_requests = {
            item.followup_id for item in result.pending_input_requests
        }
        created: list[PendingInputRequest] = []
        for proposed in gaps:
            followup_id = _safe_id("followup", str(proposed["gap_id"]))
            if followup_id in existing or not proposed["actionable"]:
                continue
            claim_id = proposed.get("claim_id")
            normalised_claim = (
                _safe_id("claim", str(claim_id)) if claim_id else None
            )
            if normalised_claim is not None and normalised_claim not in claim_index:
                continue
            source_ids = [
                source_id
                for raw in proposed["source_ids"]
                if (source_id := self._source_ref(result, raw)) in source_index
            ]
            evidence_ids = [
                item["evidence_id"]
                for item in result.evidence
                if normalised_claim is not None and item["claim_id"] == normalised_claim
            ]
            followup_row = {
                "followup_id": followup_id,
                "claim_id": normalised_claim,
                "gap": proposed["cause"],
                "exact_action": proposed["exact_action"],
                "decision_change": proposed["decision_change"],
                "owner_branch_id": branch.branch_id,
                "state": "requested",
                "evidence_ids": evidence_ids,
                "source_ids": source_ids,
            }
            if normalised_claim is None:
                followup_row["kind"] = "worker-gap"
                followup_row["attempt_id"] = attempt.attempt_id
            result.followups.append(followup_row)
            existing.add(followup_id)
            if (
                followup_id not in existing_requests
                and not self._roster_panel_finishes_with_notes(result)
                and phase_purpose(branch.branch_id) != "web_followup"
            ):
                request = validate_pending_input_request(
                    PendingInputRequest(
                        request_id=_safe_id("input-request", followup_id),
                        kind=InputRequestKind.FOLLOWUP_RESPONSE,
                        state=InputLifecycleState.OPEN,
                        branch_id=branch.branch_id,
                        attempt_id=attempt.attempt_id,
                        followup_id=followup_id,
                        prompt=str(proposed["exact_action"]),
                    )
                )
                result.pending_input_requests.append(request)
                created.append(request)
                existing_requests.add(followup_id)
                self._emit("research_input_requested", request.to_dict())
            # A run-level access/capability gap may legitimately exist before
            # any atomic claim can be established.  Preserve it as an
            # auditable FOLLOWUP_REQUIRED item, but do not fabricate a claim or
            # ledger event merely to satisfy the frozen final contract.
            if normalised_claim is not None:
                self._append_ledger_revision(result, normalised_claim)
        return created

    def _reconcile_actionable_gap_followups(
        self, result: ControllerResult, branch: DynamicBranch
    ) -> None:
        """Give every ``followup_required`` claim the follow-up it promises.

        A worker sets ``actionable_gap`` on a claim, which makes its evidence
        packet ``followup_required`` (`_insufficient_evidence`), but the
        follow-up object is only born from a separate ``gaps`` row marked
        ``actionable``. Those two worker fields can disagree, and when they do
        the run finishes with a ledger event the frozen contract refuses:
        ``followup_required needs an explicit follow-up object``.

        The claim said the gap is actionable, so the honest repair is to record
        the follow-up from the claim's own gap text rather than to soften the
        disposition and lose the signal.
        """

        covered = {item["claim_id"] for item in result.followups}
        for packet in result.evidence:
            claim_id = packet["claim_id"]
            if packet.get("disposition") != "followup_required" or claim_id in covered:
                continue
            followup_id = _safe_id("followup", f"claim-gap:{claim_id}")
            gap = str(
                packet.get("exact_gap")
                or "The claim names an actionable gap without naming the action."
            )
            result.followups.append(
                {
                    "followup_id": followup_id,
                    "claim_id": claim_id,
                    "gap": gap,
                    "exact_action": gap,
                    "decision_change": (
                        "Closing this gap can change the disposition of this claim."
                    ),
                    "owner_branch_id": branch.branch_id,
                    "state": "requested",
                    "evidence_ids": [
                        row["evidence_id"]
                        for row in result.evidence
                        if row["claim_id"] == claim_id
                    ],
                    "source_ids": [],
                }
            )
            covered.add(claim_id)
            result.warnings.append(
                f"{claim_id}: claim declared an actionable gap without an actionable "
                f"gaps row; follow-up {followup_id} recorded from the claim's own gap."
            )
            self._append_ledger_revision(result, claim_id)

    def _merge_coverage(
        self, coverage: tuple[dict[str, Any], ...], result: ControllerResult
    ) -> None:
        by_id = {item["item_id"]: item for item in result.coverage}
        for item in coverage:
            current = by_id.get(item["item_id"])
            if current is None:
                value = deepcopy(item)
                result.coverage.append(value)
                by_id[item["item_id"]] = value
            elif current != item:
                raise ControllerError("COVERAGE_STATE_CONFLICT", item["item_id"])

    @staticmethod
    def _finalize_branch_genealogy(result: ControllerResult) -> None:
        """Record which branch spawned which and which new sources it added."""

        sources_by_branch: dict[str, list[dict[str, Any]]] = {}
        for source in result.sources:
            branch_id = source.get("branch_id")
            if isinstance(branch_id, str) and branch_id:
                sources_by_branch.setdefault(branch_id, []).append(source)
        result.branch_genealogy = [
            {
                "branch_id": branch.branch_id,
                "parent_branch_id": branch.parent_branch_id,
                "spawned_from_source_id": branch.spawned_from_source_id,
                **(
                    {"proposed_by": branch.proposed_by}
                    if branch.proposed_by
                    else {}
                ),
                **(
                    {"verification_of": result.run_id}
                    if verification_branch_id(branch.branch_id)
                    else {}
                ),
                "new_source_ids": [
                    str(item["source_id"])
                    for item in sources_by_branch.get(branch.branch_id, [])
                    if item.get("source_id")
                ],
                "new_source_urls": [
                    str(item["url"])
                    for item in sources_by_branch.get(branch.branch_id, [])
                    if item.get("url")
                ],
            }
            for branch in result.branches
        ]

    @staticmethod
    def _finalize_coverage(result: ControllerResult) -> None:
        """One item_id, one terminal row. Merge identical sibling rows at seal.

        Append paths (artifacts, sources, worker output, rejected proposals)
        do not share a uniqueness gate; this method already did. Send order
        is append order. ``processed`` beats ``duplicate``; other soft
        terminal states keep the first row; ``processed`` vs any other
        terminal state still raises ``COVERAGE_ITEM_DUPLICATE``.
        """

        terminal = {
            "processed",
            "duplicate",
            "inaccessible",
            "excluded",
            "failed",
            "drift",
        }
        soft = {"duplicate", "inaccessible", "excluded", "failed", "drift"}
        groups: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for row in result.coverage:
            item_id = str(row["item_id"])
            if item_id not in groups:
                order.append(item_id)
                groups[item_id] = []
            groups[item_id].append(row)
        merged: list[dict[str, Any]] = []
        extra_rows = 0
        for item_id in order:
            rows = groups[item_id]
            for row in rows:
                if row["state"] not in terminal:
                    raise ControllerError("COVERAGE_STATE_NON_TERMINAL", item_id)
            if len(rows) == 1:
                merged.append(rows[0])
                continue
            winner_state = str(rows[0]["state"])
            for row in rows[1:]:
                state = str(row["state"])
                if state == winner_state:
                    continue
                pair = {winner_state, state}
                if pair == {"processed", "duplicate"}:
                    winner_state = "processed"
                    continue
                if winner_state in soft and state in soft:
                    continue
                raise ControllerError(
                    "COVERAGE_ITEM_DUPLICATE",
                    f"{item_id} ({winner_state} vs {state})",
                )
            base = next(row for row in rows if row["state"] == winner_state)
            value = deepcopy(base)
            branch_ids: list[str] = []
            merged_from: list[dict[str, Any]] = []
            for row in rows:
                branch_id = row.get("branch_id")
                if isinstance(branch_id, str) and branch_id and branch_id not in branch_ids:
                    branch_ids.append(branch_id)
                if row is base:
                    continue
                note: dict[str, Any] = {"state": row["state"]}
                if isinstance(branch_id, str) and branch_id:
                    note["branch_id"] = branch_id
                if row.get("reason"):
                    note["reason"] = row["reason"]
                if row.get("url") and row.get("url") != value.get("url"):
                    note["url"] = row["url"]
                merged_from.append(note)
            value["state"] = winner_state
            value["branch_ids"] = branch_ids
            if merged_from:
                value["merged_from"] = merged_from
            merged.append(value)
            extra_rows += len(rows) - 1
        if extra_rows == 0:
            extra_rows = int(result.coverage_manifest.get("merged_rows") or 0)
        result.coverage = merged
        counts = {state: 0 for state in sorted(terminal)}
        for row in result.coverage:
            counts[row["state"]] += 1
        ResearchController._prepare_lineage(result)
        annotate_coverage_origins(result.coverage)
        discovery = web_url_discovery_metrics(result.sources)
        result.coverage_manifest = {
            "bounded_to": "provider_visible_result_set",
            "completeness_claim": False,
            "item_count": len(result.coverage),
            "counts": counts,
            "merged_rows": extra_rows,
            "social_scope": result.request.get("social_scope"),
            "time_window": result.request.get("time_window"),
            "sources_by_origin": summarize_sources_by_origin(
                result.sources,
                tool_call_counts(
                    journal_events=result.journal_events,
                    provider_receipts=result.provider_receipts,
                ),
                evidence=result.evidence,
                claims=result.claims,
            ),
            "n_web_exclusive": discovery["n_web_exclusive"],
            "shared_urls": discovery["shared_urls"],
        }

    @staticmethod
    def _prepare_lineage(result: ControllerResult) -> None:
        annotate_source_origins(result.sources)
        bind_discovered_via(
            result.sources, result.source_aliases, result.journal_events
        )
        apply_only_x_claim_followup(result)

    @staticmethod
    def _aggregate_telemetry(result: ControllerResult) -> None:
        receipts = result.provider_receipts
        budget_keys = {
            key: result.telemetry.get(key)
            for key in (
                "budget_observed_tokens",
                "budget_usage_missing",
                "budget_stop_reason",
                "stopped_by_budget",
                "budget_counted_attempt_ids",
                "empty_retry_seed_urls",
                "seeded_source_counts",
                "lost_member_reassigned_to",
                "required_tools_by_branch",
                "mcp_infrastructure_retries",
                "search_plan",
                "web_followup",
            )
            if isinstance(result.telemetry, Mapping) and key in result.telemetry
        }
        result.telemetry = {
            "provider_calls": sum(int(row.get("provider_call_count", 1)) for row in receipts),
            "tool_calls": sum(len(row.get("tool_receipts", [])) for row in receipts),
            "input_tokens": (
                sum(row["input_tokens"] for row in receipts)
                if receipts and all(row.get("input_tokens") is not None for row in receipts)
                else None
            ),
            "output_tokens": (
                sum(row["output_tokens"] for row in receipts)
                if receipts and all(row.get("output_tokens") is not None for row in receipts)
                else None
            ),
            "total_tokens": (
                sum(row["total_tokens"] for row in receipts)
                if receipts and all(row.get("total_tokens") is not None for row in receipts)
                else None
            ),
            "cost": (
                sum(float(row["cost"]) for row in receipts)
                if receipts and all(row.get("cost") is not None for row in receipts)
                else None
            ),
            "latency_ms": sum(int(row.get("duration_ms") or 0) for row in receipts),
            **budget_keys,
        }

    def _merge_branch_proposals(
        self,
        proposals: tuple[dict[str, Any], ...],
        parent: DynamicBranch,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
    ) -> list[DynamicBranch]:
        if phase_purpose(parent.branch_id) == "web_followup":
            return []
        if result.selection_mode == "CLIENT_SELECTED":
            if proposals and not _branch_budget_enabled(result.request):
                warning = (
                    "CLIENT_SELECTED roster ignored worker branch_proposals; "
                    "topology is client-owned."
                )
                if warning not in result.warnings:
                    result.warnings.append(warning)
            return []
        parent_ledger_sources = [
            source
            for source in result.sources
            if source.get("branch_id") == parent.branch_id
        ]
        if not parent_ledger_sources and proposals:
            for proposed in proposals:
                result.coverage.append(
                    {
                        "item_id": str(proposed["branch_id"]),
                        "state": "excluded",
                        "reason": (
                            "Parent closed with 0 new ledger sources; "
                            "daughters were not spawned."
                        ),
                    }
                )
            return []
        added: list[DynamicBranch] = []
        signatures = {
            self._branch_signature(branch.capability, branch.objective, branch.source_ids)
            for branch in result.branches
        }
        for proposed in proposals:
            raw_source_ids = proposed["source_ids"]
            source_ids = tuple(
                source_id
                for raw in raw_source_ids
                if (source_id := self._source_ref(result, raw)) in source_index
            )
            if raw_source_ids and len(source_ids) != len(raw_source_ids):
                result.warnings.append(
                    f"Branch proposal {proposed['branch_id']} referenced unknown source IDs and was rejected."
                )
                continue
            capability = proposed["capability"]
            proposed_root_claim = proposed.get("root_claim_id") or parent.root_claim_id
            if proposed_root_claim and not any(
                claim["claim_id"] == proposed_root_claim for claim in result.claims
            ):
                result.warnings.append(
                    f"Branch proposal {proposed['branch_id']} referenced an unknown root claim and was rejected."
                )
                continue
            signature = self._branch_signature(capability, proposed["objective"], source_ids)
            if signature in signatures:
                result.coverage.append(
                    {
                        "item_id": str(proposed["branch_id"]),
                        "state": "duplicate",
                        "reason": "No-gain branch proposal duplicated an existing objective/capability/source set.",
                    }
                )
                continue
            # Materiality: a child either follows a known lead or applies a new
            # non-substitutable capability.  Restating the principal task alone
            # never creates another worker.
            different_capability = capability != parent.capability
            if not source_ids and not (
                different_capability and proposed.get("why_non_substitutable")
            ):
                result.coverage.append(
                    {
                        "item_id": str(proposed["branch_id"]),
                        "state": "excluded",
                        "reason": "Proposal had no material source lead or non-substitutable capability.",
                    }
                )
                continue
            branch_id = _safe_id("branch", str(proposed["branch_id"]))
            if branch_id in branch_index:
                raise ControllerError("BRANCH_ID_COLLISION", branch_id)
            spawned_from = source_ids[0] if source_ids else None
            causal_event_id = (
                source_index[spawned_from].get("origin_event_id")
                if spawned_from
                else self._emit(
                    "expansion_requested",
                    {
                        "parent_branch_id": parent.branch_id,
                        "capability": capability,
                        "objective": proposed["objective"],
                    },
                )
            )
            if not causal_event_id:
                raise ControllerError(
                    "BRANCH_CAUSAL_ORIGIN_MISSING", str(proposed["branch_id"])
                )
            child = DynamicBranch(
                branch_id=branch_id,
                parent_branch_id=parent.branch_id,
                capability=capability,
                objective=proposed["objective"],
                source_ids=source_ids,
                rationale=proposed["rationale"],
                why_non_substitutable=proposed.get("why_non_substitutable"),
                root_claim_id=proposed.get("root_claim_id") or parent.root_claim_id,
                spawned_from_source_id=spawned_from,
                origin_event_id=str(causal_event_id),
                idempotency_key=_safe_id("branch-key", f"{result.run_id}:{branch_id}"),
            )
            result.branches.append(child)
            branch_index[branch_id] = child
            added.append(child)
            signatures.add(signature)
            self._emit(
                "branch_promoted",
                {
                    **child.to_dict(),
                    "proposal_parent_branch_id": parent.branch_id,
                },
            )
            self._emit("branch_created", child.to_dict())
        return added

    def _maybe_plan_branch_proposal_wave(
        self,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
        retained_index: Mapping[str, Any],
        *,
        wave_attempts: tuple[DynamicAttempt, ...] | None = None,
    ) -> None:
        """Turn ranked lens proposals into sibling attempts under a sealed budget.

        CLIENT_SELECTED only. Budget 0/0/0 is a no-op so roster topology stays
        client-owned, and a zero on a single axis inside an enabled budget is a
        cap of zero on that axis: only an explicit `null` means "no cap".
        Planned branches enter the next execute-loop wave the same way
        intra-wave retries do: PENDING + `_branch_is_runnable`.
        """

        if result.selection_mode != "CLIENT_SELECTED":
            return
        if not _branch_budget_enabled(result.request):
            return
        budget = effective_branch_budget(result.request.get("branch_budget"))
        max_per_lens = _branch_budget_cap(budget["max_per_lens"])
        max_total = _branch_budget_cap(budget["max_total"])
        max_waves = _branch_budget_cap(budget["max_waves"])
        consumed = self._consumed_proposal_ids(result)
        candidates = self._unconsumed_wave_proposals(
            result, wave_attempts, consumed
        )
        if not candidates:
            return
        waves_used = self._proposal_waves_planned(result)
        over_waves = waves_used >= max_waves
        existing_keys = {
            _proposal_question_key(branch.capability, branch.objective)
            for branch in result.branches
        }
        executed_total = sum(
            1
            for event in result.journal_events
            if event.get("event_type") == "branch_proposal_planned"
        )
        executed_per_lens: dict[str, int] = {}
        for event in result.journal_events:
            if event.get("event_type") != "branch_proposal_planned":
                continue
            payload = event.get("payload") or {}
            lens_id = str(payload.get("lens_branch_id") or "")
            executed_per_lens[lens_id] = executed_per_lens.get(lens_id, 0) + 1
        kept_keys = set(existing_keys)
        planned_this_wave = 0
        for item in candidates:
            proposed = item["proposal"]
            parent: DynamicBranch = item["branch"]
            attempt: DynamicAttempt = item["attempt"]
            proposal_id = str(proposed["branch_id"])
            reason = self._proposal_skip_reason(
                result,
                proposed,
                parent,
                source_index,
                retained_index,
                kept_keys=kept_keys,
                over_waves=over_waves,
                executed_total=executed_total + planned_this_wave,
                executed_for_lens=executed_per_lens.get(parent.branch_id, 0),
                max_per_lens=max_per_lens,
                max_total=max_total,
            )
            if reason is not None:
                self._skip_branch_proposal(
                    result, proposed, parent, attempt, reason
                )
                continue
            child = self._plan_branch_proposal(
                result,
                branch_index,
                source_index,
                proposed,
                parent,
                attempt,
                wave_index=waves_used + 1,
            )
            if child is None:
                continue
            planned_this_wave += 1
            executed_per_lens[parent.branch_id] = (
                executed_per_lens.get(parent.branch_id, 0) + 1
            )
            kept_keys.add(
                _proposal_question_key(child.capability, child.objective)
            )

    @staticmethod
    def _consumed_proposal_ids(result: ControllerResult) -> set[str]:
        consumed: set[str] = set()
        for event in result.journal_events:
            if event.get("event_type") not in {
                "branch_proposal_planned",
                "branch_proposal_skipped",
            }:
                continue
            payload = event.get("payload") or {}
            proposal_id = payload.get("proposal_branch_id")
            if isinstance(proposal_id, str) and proposal_id:
                consumed.add(proposal_id)
        return consumed

    @staticmethod
    def _proposal_waves_planned(result: ControllerResult) -> int:
        waves = [
            int((event.get("payload") or {}).get("wave_index") or 0)
            for event in result.journal_events
            if event.get("event_type") == "branch_proposal_planned"
        ]
        return max(waves) if waves else 0

    def _unconsumed_wave_proposals(
        self,
        result: ControllerResult,
        wave_attempts: tuple[DynamicAttempt, ...] | None,
        consumed: set[str],
    ) -> list[dict[str, Any]]:
        attempt_index = {attempt.attempt_id: attempt for attempt in result.attempts}
        branch_index = {branch.branch_id: branch for branch in result.branches}
        if wave_attempts is None:
            selected = [
                attempt
                for attempt in result.attempts
                if attempt.status == "COMPLETED"
            ]
        else:
            selected = [
                attempt
                for attempt in wave_attempts
                if attempt.status == "COMPLETED"
            ]
        rows: list[dict[str, Any]] = []
        for attempt in selected:
            output = result.attempt_outputs.get(attempt.attempt_id) or {}
            parent = branch_index.get(attempt.branch_id)
            if parent is None:
                continue
            if phase_purpose(parent.branch_id) == "web_followup":
                for proposed in output.get("branch_proposals") or []:
                    self._skip_branch_proposal(result, proposed, parent, attempt, "host_followup_phase")
                continue
            for proposed in output.get("branch_proposals") or []:
                proposal_id = str(proposed.get("branch_id") or "")
                if not proposal_id or proposal_id in consumed:
                    continue
                rows.append(
                    {
                        "proposal": proposed,
                        "attempt": attempt_index[attempt.attempt_id],
                        "branch": parent,
                    }
                )
        return rows

    def _proposal_skip_reason(
        self,
        result: ControllerResult,
        proposed: Mapping[str, Any],
        parent: DynamicBranch,
        source_index: Mapping[str, Mapping[str, Any]],
        retained_index: Mapping[str, Any],
        *,
        kept_keys: set[str],
        over_waves: bool,
        executed_total: int,
        executed_for_lens: int,
        max_per_lens: int,
        max_total: int,
    ) -> str | None:
        if over_waves:
            return "over_waves"
        question = _proposal_question_key(
            str(proposed.get("capability") or parent.capability),
            str(proposed.get("objective") or ""),
        )
        if question in kept_keys:
            roster_match = next(
                (
                    branch
                    for branch in result.branches
                    if not branch.proposed_by
                    and _proposal_question_key(branch.capability, branch.objective)
                    == question
                ),
                None,
            )
            return "duplicate_branch" if roster_match is not None else "duplicate_target"
        source_ids = tuple(
            source_id
            for raw in (proposed.get("source_ids") or ())
            if (source_id := self._source_ref(result, raw)) in source_index
        )
        if source_ids and all(source_id in retained_index for source_id in source_ids):
            same_spawn = next(
                (
                    branch
                    for branch in result.branches
                    if not branch.proposed_by
                    and branch.spawned_from_source_id in source_ids
                    and _proposal_question_key(branch.capability, branch.objective)
                    == question
                ),
                None,
            )
            if same_spawn is not None:
                return "duplicate_source"
        if executed_for_lens >= max_per_lens:
            return "over_per_lens"
        if executed_total >= max_total:
            return "over_total"
        return None

    @staticmethod
    def _roster_member_for_role(
        result: ControllerResult, role: str
    ) -> dict[str, Any] | None:
        for member in result.roster_bindings.values():
            if str(member.get("member_id") or "") == role:
                return member
            if str(member.get("profile_id") or "") == role:
                return member
        return None

    def _skip_branch_proposal(
        self,
        result: ControllerResult,
        proposed: Mapping[str, Any],
        parent: DynamicBranch,
        attempt: DynamicAttempt,
        reason: str,
    ) -> None:
        proposal_id = str(proposed["branch_id"])
        self._emit(
            "branch_proposal_skipped",
            {
                "proposal_branch_id": proposal_id,
                "reason": reason,
                "proposed_by": attempt.attempt_id,
                "lens_branch_id": parent.branch_id,
                "objective": str(proposed.get("objective") or ""),
            },
        )
        followup_id = _safe_id("followup", f"branch-proposal:{proposal_id}")
        if any(item["followup_id"] == followup_id for item in result.followups):
            return
        result.followups.append(
            {
                "followup_id": followup_id,
                "claim_id": None,
                "kind": "branch-proposal",
                "gap": "branch-proposal",
                "exact_action": str(proposed.get("objective") or proposal_id),
                "decision_change": str(
                    proposed.get("rationale")
                    or "Lens proposed a line of search beyond the sealed budget."
                ),
                "owner_branch_id": parent.branch_id,
                "state": "requested",
                "evidence_ids": [],
                "source_ids": list(proposed.get("source_ids") or []),
                "attempt_id": attempt.attempt_id,
                "skip_reason": reason,
            }
        )

    def _plan_branch_proposal(
        self,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
        proposed: Mapping[str, Any],
        parent: DynamicBranch,
        attempt: DynamicAttempt,
        *,
        wave_index: int,
    ) -> DynamicBranch | None:
        proposer = result.roster_bindings.get(parent.branch_id)
        requested_role = proposed.get("role")
        if isinstance(requested_role, str):
            requested_role = requested_role.strip() or None
        else:
            requested_role = None
        role_binding = "inherited"
        member = proposer
        if requested_role is not None:
            named = self._roster_member_for_role(result, requested_role)
            if named is not None:
                member = named
                role_binding = "named"
            else:
                role_binding = "unresolved_role_inherited"
        if member is None:
            self._skip_branch_proposal(
                result, proposed, parent, attempt, "unknown_role"
            )
            return None
        snapshot = self._resolve_roster_snapshot(member)
        raw_source_ids = tuple(proposed.get("source_ids") or ())
        source_ids = tuple(
            source_id
            for raw in raw_source_ids
            if (source_id := self._source_ref(result, raw)) in source_index
        )
        branch_id = _safe_id("branch", f"proposal:{proposed['branch_id']}")
        if branch_id in branch_index:
            self._skip_branch_proposal(
                result, proposed, parent, attempt, "duplicate_branch"
            )
            return None
        spawned_from = source_ids[0] if source_ids else None
        binding = deepcopy(dict(member))
        binding["focus"] = str(proposed["objective"])
        binding["sharpened"] = True
        child = DynamicBranch(
            branch_id=branch_id,
            parent_branch_id=parent.branch_id,
            capability=str(snapshot["capability"]),
            objective=str(proposed["objective"]),
            status="PENDING",
            source_ids=source_ids or parent.source_ids,
            rationale=str(proposed.get("rationale") or "Lens-proposed sibling attempt."),
            why_non_substitutable=proposed.get("why_non_substitutable"),
            root_claim_id=proposed.get("root_claim_id") or parent.root_claim_id,
            spawned_from_source_id=spawned_from,
            origin_event_id=None,
            idempotency_key=_safe_id("branch-key", f"{result.run_id}:{branch_id}"),
            proposed_by=attempt.attempt_id,
        )
        planned_event = {
            "proposal_branch_id": str(proposed["branch_id"]),
            "branch_id": child.branch_id,
            "proposed_by": attempt.attempt_id,
            "lens_branch_id": parent.branch_id,
            "wave_index": wave_index,
            "objective": child.objective,
            "role": binding.get("member_id"),
            "requested_role": requested_role,
            "role_binding": role_binding,
            "bound_member_id": binding.get("member_id"),
            "bound_profile_id": binding.get("profile_id"),
        }
        child.origin_event_id = self._emit("branch_proposal_planned", planned_event)
        self._emit("branch_created", child.to_dict())
        result.branches.append(child)
        branch_index[branch_id] = child
        result.roster_bindings[branch_id] = binding
        return child

    def _verification_pre_snapshot(self, result: ControllerResult) -> dict[str, Any]:
        from .eval_gate import metrics_from_parts
        from .proposition_identity import summarize_propositions
        from .source_origin import web_url_discovery_metrics

        claim_ids = [
            str(row.get("claim_id"))
            for row in result.claims
            if isinstance(row, Mapping) and row.get("claim_id")
        ]
        metrics = metrics_from_parts(
            contract_emitted=True,
            claims=result.claims,
            evidence=result.evidence,
            sources=result.sources,
            published_claim_ids=claim_ids,
            ledger_revisions=result.ledger_revisions,
            unique_propositions=int(
                summarize_propositions(result).get("unique_propositions") or 0
            ),
        )
        discovery = web_url_discovery_metrics(result.sources)
        metrics["n_web_exclusive"] = int(discovery.get("n_web_exclusive") or 0)
        return metrics

    @staticmethod
    def _retry_scope_key(result: ControllerResult, branch: DynamicBranch) -> str:
        batch = ((result.telemetry.get("web_followup") or {}).get("branches") or {}).get(branch.branch_id) or {}
        return str(batch.get("retry_branch_id") or branch.branch_id)

    def _maybe_plan_web_followup(
        self, result: ControllerResult, branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
    ) -> None:
        if "search_plan" not in result.request:
            return
        if any(b.branch_id != ROSTER_ROOT_BRANCH_ID and phase_purpose(b.branch_id) == "discovery"
               and b.status not in {"MERGED", "STOPPED", "BLOCKED"} for b in result.branches):
            return
        if result.telemetry.get("web_followup", {}).get("planned"):
            update_web_followup(result)
            return
        self._prepare_lineage(result)
        block = freeze_manifest(result)
        result.telemetry["web_followup"] = block
        grouped: dict[str, list[str]] = {}
        for cid, target in block["targets"].items():
            grouped.setdefault(target["member_id"], []).append(cid)
        from .provider import MAX_WORKER_PROMPT_BYTES
        block["packing"] = {}
        for member_id, ids in grouped.items():
            candidates = deque([ids])
            chunk_index = 0
            while candidates:
                selected = candidates.popleft()
                child, binding, batch = self._web_followup_branch(result, branch_index, member_id, selected, chunk_index)
                size = self._web_followup_prompt_bytes(result, child, binding, batch)
                packing = block["packing"].setdefault(member_id, {
                    "full_prompt_bytes": size, "limit_bytes": MAX_WORKER_PROMPT_BYTES, "chunks": 0})
                if size > MAX_WORKER_PROMPT_BYTES:
                    packing["split_reason"] = "prompt_byte_limit"
                    if len(selected) > 1:
                        middle = len(selected) // 2
                        candidates.appendleft(selected[middle:])
                        candidates.appendleft(selected[:middle])
                    else:
                        block["targets"][selected[0]].update(outcome="prompt_budget_exceeded",
                            prompt_bytes=size, limit_bytes=MAX_WORKER_PROMPT_BYTES)
                    continue
                batch["prompt_bytes"] = size
                block["branches"][child.branch_id] = batch
                result.roster_bindings[child.branch_id] = binding
                result.branches.append(child)
                branch_index[child.branch_id] = child
                packing["chunks"] += 1
                chunk_index += 1
                self._emit("branch_created", {**child.to_dict(), "phase_purpose": "web_followup"})
        update_web_followup(result)

    def _web_followup_branch(self, result: ControllerResult,
            branch_index: Mapping[str, DynamicBranch], member_id: str, ids: list[str],
            chunk_index: int) -> tuple[DynamicBranch, dict[str, Any], dict[str, Any]]:
        block = result.telemetry["web_followup"]
        target = block["targets"][ids[0]]
        parent = branch_index[target["owner_branch_id"]]
        identity = [(cid, block["targets"][cid]["text_sha256"]) for cid in ids]
        branch_id = _safe_id("branch", f"web-followup:{result.run_id}:{member_id}:{followup_digest(identity)[:16]}")
        objective = (
            "Verify ALL of these exact target claims against primary web material. Return ordinary claims "
            "with a unique claim_id per evidence row, parent_claim_id set to the exact target ID, "
            "the exact target text and a retained supporting or contradicting quote. "
            "Keep every distinct quote/relation in its own row, or return a gap per target. "
            "Do not propose branches.\n" + json.dumps([
                {"claim_id": cid, "text": block["targets"][cid]["text"]} for cid in ids], ensure_ascii=False)
        )
        binding = deepcopy(result.roster_bindings.get(parent.branch_id) or {})
        owner_selection = next((row for row in reversed(result.profile_selections)
            if row.get("branch_id") == parent.branch_id), None)
        if owner_selection and not binding.get("profile_id"):
            pin = owner_selection["profile_ref"]
            binding.update(profile_id=pin["profile_id"], profile_version=pin["version"],
                           profile_content_sha256=pin["content_sha256"])
        binding.update(member_id=member_id, focus=objective, lens_origin="web_followup")
        retry_branch = _safe_id("branch", f"roster:{member_id}") if result.selection_mode == "CLIENT_SELECTED" else parent.branch_id
        # A host phase/chunk cannot mint another allowance after any bound
        # discovery branch of this member consumed its native infra retry.
        retry_branch = next((bid for bid in (result.telemetry.get("mcp_infrastructure_retries") or {})
            if (result.roster_bindings.get(bid) or {}).get("member_id") == member_id), retry_branch)
        source_ids = sorted({sid for cid in ids for sid in block["targets"][cid]["source_ids"]})
        child = DynamicBranch(branch_id=branch_id, parent_branch_id=parent.branch_id,
            capability=parent.capability, objective=objective, status="PENDING", source_ids=tuple(source_ids),
            rationale="Host-owned finite primary-web follow-up batch.",
            idempotency_key=_safe_id("branch-key", f"{result.run_id}:{branch_id}"))
        return child, binding, {"member_id": member_id, "claim_ids": ids,
            "owner_branch_id": parent.branch_id, "retry_branch_id": retry_branch, "chunk_index": chunk_index}

    def _web_followup_prompt_bytes(self, result: ControllerResult, branch: DynamicBranch,
            binding: Mapping[str, Any], batch: Mapping[str, Any]) -> int:
        """Measure the existing renderer and ancestry closure without dispatch or archival writes."""
        from .provider import _build_prompt
        probe = copy(result)
        probe.telemetry = deepcopy(result.telemetry)
        probe.telemetry["web_followup"]["branches"][branch.branch_id] = dict(batch)
        probe.roster_bindings = {**result.roster_bindings, branch.branch_id: dict(binding)}
        branch = replace(branch, status="LEASED", physical_attempts=1)
        attempt = DynamicAttempt(attempt_id=self._attempt_id(result, branch, 1), branch_id=branch.branch_id,
            session_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"research-swarm:{result.run_id}:{branch.branch_id}:1")),
            role="panel" if result.route_mode == "PANEL" else "principal", topology_mode=result.route_mode,
            worker_id=_safe_id("worker", self._attempt_identity_key(result, branch, 1)),
            idempotency_key=_safe_id("attempt-key", f"{result.run_id}:{branch.branch_id}:1"))
        owner_selection = next((row for row in reversed(result.profile_selections)
            if row.get("branch_id") == batch["owner_branch_id"]), None)
        probe.profile_selections = list(result.profile_selections)
        if owner_selection:
            attempt.profile_ref = deepcopy(owner_selection["profile_ref"])
            probe.profile_selections.append({**owner_selection, "attempt_id": attempt.attempt_id,
                                            "branch_id": branch.branch_id})
        return len(_build_prompt(self._build_provider_invocation(probe, branch, attempt)).encode("utf-8"))

    def _maybe_plan_verification_wave(
        self,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        source_index: dict[str, dict[str, Any]],
    ) -> None:
        if result.selection_mode != "CLIENT_SELECTED":
            return
        if not request_verification_enabled(result.request):
            return
        block = result.verification
        if isinstance(block, Mapping) and block.get("planned"):
            return
        pending = [
            branch
            for branch in result.branches
            if self._branch_is_runnable(result, branch)
            and not verification_branch_id(branch.branch_id)
        ]
        if pending:
            return
        pin = result.request.get("verification")
        if not isinstance(pin, Mapping):
            return
        discovery_profiles = {
            str(member.get("profile_id") or "")
            for member_id, member in result.roster_bindings.items()
            if not verification_branch_id(member_id)
            and isinstance(member, Mapping)
        }
        if str(pin.get("profile_id") or "") in discovery_profiles:
            raise ControllerError(
                "VERIFIER_PROFILE_NOT_DISTINCT",
                "verification.profile_id must differ from discovery roster profiles",
            )
        member = {
            "member_id": "verifier",
            "profile_id": pin["profile_id"],
            "profile_version": pin["profile_version"],
            "profile_content_sha256": pin["profile_content_sha256"],
        }
        snapshot = self._resolve_roster_snapshot(member)
        sample = sample_propositions(
            result.claims,
            result.evidence,
            sources=result.sources,
            max_claims=int(pin["sample"]["max_claims"]),
        )
        chunked = chunk_batches(
            sample["selected"],
            max_claims_per_attempt=int(pin["budget"]["max_claims_per_attempt"]),
            max_attempts=int(pin["budget"]["max_attempts"]),
        )
        skipped: dict[str, int] = {}
        if sample["unsampled"]:
            skipped["over_sample"] = len(sample["unsampled"])
        if chunked["over_budget"]:
            skipped["over_budget"] = len(chunked["over_budget"])
        planned_rows: list[dict[str, Any]] = []
        batches_meta: list[dict[str, Any]] = []
        for index, batch in enumerate(chunked["batches"]):
            child = self._plan_verification_branch(
                result, branch_index, snapshot, batch, index
            )
            claim_ids = [str(row["claim_id"]) for row in batch]
            batches_meta.append({"branch_id": child.branch_id, "claim_ids": claim_ids})
            planned_rows.extend(dict(row) for row in batch)
            self._emit(
                "verification_planned",
                {
                    "branch_id": child.branch_id,
                    "claim_ids": claim_ids,
                    "wave_index": index,
                },
            )
        if not chunked["batches"]:
            self._emit("verification_skipped", {"reason": "empty_sample"})
        unsampled_ids = list(sample["unsampled_claim_ids"]) + list(
            chunked["over_budget_claim_ids"]
        )
        result.verification = {
            "mode": "adversarial",
            "algorithm": sample["algorithm"],
            "planned": True,
            "profile_id": pin["profile_id"],
            "sample": {
                "max_claims": sample["max_claims"],
                "universe_size": sample["universe_size"],
                "selected_claim_ids": [row["claim_id"] for row in planned_rows],
                "selected_proposition_ids": [
                    row["proposition_id"] for row in planned_rows
                ],
                "unsampled_claim_ids": unsampled_ids,
            },
            "budget": dict(pin["budget"]),
            "batches": batches_meta,
            "pre_verification": self._verification_pre_snapshot(result),
            "attempts": {
                "planned": len(chunked["batches"]),
                "executed": 0,
                "skipped_by_reason": skipped,
            },
            "sampled_rows": planned_rows,
        }

    def _plan_verification_branch(
        self,
        result: ControllerResult,
        branch_index: dict[str, DynamicBranch],
        snapshot: Mapping[str, Any],
        batch: Sequence[Mapping[str, Any]],
        index: int,
    ) -> DynamicBranch:
        branch_id = _safe_id("branch", f"verification:{result.run_id}:{index}")
        objective = pack_batch_objective(batch)
        binding = {
            "member_id": f"verifier-{index}",
            "profile_id": snapshot["profile_id"],
            "profile_version": snapshot["version"],
            "profile_content_sha256": snapshot["content_sha256"],
            "mission": snapshot["mission"],
            "focus": objective,
            "starter_queries": ["refute retained claims against sources"],
            "lens_origin": "verification",
            "sharpened": True,
        }
        parent = next(
            branch
            for branch in result.branches
            if branch.branch_id == ROSTER_ROOT_BRANCH_ID
        )
        child = DynamicBranch(
            branch_id=branch_id,
            parent_branch_id=parent.branch_id,
            capability=str(snapshot["capability"]),
            objective=objective,
            status="PENDING",
            source_ids=tuple(parent.source_ids),
            rationale="Optional adversarial verification wave.",
            idempotency_key=_safe_id("branch-key", f"{result.run_id}:{branch_id}"),
        )
        result.branches.append(child)
        branch_index[branch_id] = child
        result.roster_bindings[branch_id] = binding
        self._emit("branch_created", child.to_dict())
        return child

    def _finalize_verification(self, result: ControllerResult) -> None:
        if not request_verification_enabled(result.request):
            result.verification = {"mode": "off"}
            return
        block = result.verification
        if not isinstance(block, Mapping) or not block.get("planned"):
            result.verification = {
                "mode": "adversarial",
                "planned": False,
                "verdicts": [],
                "survival": survival_block([], retained=len(result.claims)),
                "attempts": {
                    "planned": 0,
                    "executed": 0,
                    "skipped_by_reason": {"not_planned": 1},
                },
            }
            return
        rows_by_id = {
            str(row["claim_id"]): dict(row)
            for row in (block.get("sampled_rows") or [])
            if isinstance(row, Mapping) and row.get("claim_id")
        }
        results_by_claim: dict[str, dict[str, Any]] = {}
        known_source_ids: set[str] = set()
        failed: list[str] = []
        failed_reason = "verifier_attempt_failed"
        executed = 0
        for meta in block.get("batches") or []:
            if not isinstance(meta, Mapping):
                continue
            branch_id = str(meta.get("branch_id") or "")
            claim_ids = [str(item) for item in (meta.get("claim_ids") or [])]
            attempts = [
                attempt for attempt in result.attempts if attempt.branch_id == branch_id
            ]
            if not attempts:
                failed.extend(claim_ids)
                continue
            attempt = attempts[-1]
            if attempt.status == "COMPLETED":
                executed += 1
                output = result.attempt_outputs.get(attempt.attempt_id) or {}
                results_by_claim.update(results_by_claim_from_output(output))
                if isinstance(output, Mapping):
                    for source in output.get("sources") or []:
                        if not isinstance(source, Mapping) or not source.get("source_id"):
                            continue
                        if source.get("access_state") == "retrieved":
                            known_source_ids.add(str(source["source_id"]))
            else:
                failed.extend(claim_ids)
                code = (attempt.outcome or {}).get("code")
                if code == TOOL_POLICY_VIOLATION:
                    failed_reason = "verifier_tool_policy"
        sampled = []
        for meta in block.get("batches") or []:
            if not isinstance(meta, Mapping):
                continue
            for claim_id in meta.get("claim_ids") or []:
                row = rows_by_id.get(str(claim_id))
                if row is not None:
                    sampled.append(row)
        verdicts = attach_verification_classes(
            map_verdicts(
                sampled,
                results_by_claim=results_by_claim,
                failed_claim_ids=failed,
                failed_reason=failed_reason,
                known_source_ids=known_source_ids,
            ),
            evidence=result.evidence,
            sources=result.sources,
        )
        retained = int(
            (block.get("sample") or {}).get("universe_size") or len(result.claims)
        )
        unsampled = len((block.get("sample") or {}).get("unsampled_claim_ids") or [])
        mutable = dict(block)
        mutable["verdicts"] = verdicts
        mutable["survival"] = survival_block(
            verdicts, retained=retained, unsampled=unsampled
        )
        mutable["attempts"] = dict(mutable.get("attempts") or {})
        mutable["attempts"]["executed"] = executed
        mutable.pop("sampled_rows", None)
        result.verification = mutable

    @staticmethod
    def _branch_signature(capability: str, objective: str, source_ids: tuple[str, ...]) -> str:
        # A worker cannot evade no-gain dedupe by paraphrasing an objective.
        # The materially relevant identity is the capability plus novel leads;
        # a no-lead specialist gets at most one branch per capability.
        value = {
            "capability": capability,
            "source_ids": sorted(source_ids),
        }
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def _update_route(self, result: ControllerResult) -> None:
        frontier = [
            branch
            for branch in result.branches
            if branch.status in {"PENDING", "LEASED", "RUNNING"}
        ]
        if result.selection_mode == "CLIENT_SELECTED":
            if not frontier:
                result.route_reason = "No active CLIENT_SELECTED roster member remains."
            else:
                result.route_mode = result.executed_topology
                result.route_reason = (
                    f"CLIENT_SELECTED {result.executed_topology} roster; "
                    f"{len(frontier)} active member branch(es)."
                )
            return
        if not frontier:
            # Preserve the topology that actually executed; the canonical
            # router intentionally sees an empty terminal frontier as SINGLE.
            if result.route_mode == "SINGLE":
                result.route_reason = "No active branch remains."
            return
        requested = str(result.request.get("mode", "AUTO")).upper()
        # BATCH/PANEL cannot be justified before the principal has discovered
        # a frontier. The root invocation is always the mandatory SINGLE.
        bootstrap = len(frontier) == 1 and frontier[0].parent_branch_id is None
        serialized_tail = (
            len(frontier) == 1
            and requested in {"BATCH", "BATCHES", "PANEL"}
            and result.executed_topology == requested
        )
        canonical_requested = "AUTO" if bootstrap or serialized_tail else requested
        canonical = [
            EvidenceBranch(
                branch_id=branch.branch_id,
                parent_branch_id=branch.parent_branch_id,
                capability=branch.capability,
                objective=branch.objective,
                status=branch.status,
                source_ids=branch.source_ids,
                rationale=branch.rationale,
                why_non_substitutable=branch.why_non_substitutable,
                root_claim_id=branch.root_claim_id,
                spawned_from_source_id=branch.spawned_from_source_id,
                origin_event_id=branch.origin_event_id,
                stop_reason=branch.stop_reason,
                next_possible_step=branch.next_possible_step,
                idempotency_key=branch.idempotency_key,
                created_at=branch.created_at,
                updated_at=branch.updated_at,
            )
            for branch in frontier
        ]
        try:
            decision = choose_route(canonical, canonical_requested)
        except Exception as exc:
            raise ControllerError("ROUTE_INVARIANT_VIOLATION", str(exc)) from exc
        selected = decision.mode.value
        reason = decision.reason
        if is_batch_mode(selected) and self.max_concurrent_workers < 2:
            if is_batch_mode(requested) and not bootstrap:
                raise ControllerError(
                    "CONTROLLED_CAPACITY_GATE_FAILED",
                    f"{selected} is valid but no calibrated parallel capacity is available",
                )
            selected = "SINGLE"
            reason = (
                f"Canonical routing selected {decision.mode.value}, but execution remains SINGLE "
                "until a calibrated capacity profile authorizes sibling workers."
            )
        elif selected == "PANEL" and self.max_concurrent_workers < 2:
            reason += (
                " The non-substitutable specialist sessions execute serially because "
                "parallel capacity has not been calibrated."
            )
            warning = (
                "PANEL executed as separate serial sessions; parallel capacity remains "
                "uncalibrated."
            )
            if warning not in result.warnings:
                result.warnings.append(warning)
        record = {
            "sequence": len(result.route_decisions) + 1,
            "mode": selected,
            "branch_ids": list(decision.branch_ids),
            "canonical_mode": decision.mode.value,
            "reason": reason,
            "occurred_at": _utc_now(),
        }
        if not result.route_decisions or any(
            result.route_decisions[-1].get(key) != record.get(key)
            for key in ("mode", "branch_ids", "reason")
        ):
            result.route_decisions.append(record)
            self._emit("route_decided", record)
        strength = {"SINGLE": 1, "BATCH": 2, "BATCHES": 2, "PANEL": 3}
        if strength[selected] > strength[result.executed_topology]:
            result.executed_topology = selected
        # Once a physical topology has been used, a one-item tail wave cannot
        # rewrite run history as SINGLE.
        result.route_mode = (
            result.executed_topology
            if strength[result.executed_topology] > strength[selected]
            else selected
        )
        result.route_reason = reason

    @staticmethod
    def _validate_source_graph(
        source_index: Mapping[str, Mapping[str, Any]],
        source_aliases: Mapping[str, str] | None = None,
        roots: Collection[str] | None = None,
    ) -> None:
        aliases = source_aliases or {}
        start_ids = list(source_index) if roots is None else list(roots)
        for source_id in start_ids:
            seen: set[str] = set()
            current: str | None = source_id
            while current is not None:
                if current in seen:
                    raise ControllerError("SOURCE_GRAPH_CYCLE", source_id)
                seen.add(current)
                node = source_index.get(current)
                if node is None:
                    resolved = resolve_registered_source_id(
                        source_index, aliases, current
                    )
                    if resolved is None:
                        raise ControllerError("SOURCE_PARENT_MISSING", current)
                    current = resolved
                    continue
                current = node.get("parent_source_id")

    @staticmethod
    def _derive_stop_reason(result: ControllerResult) -> str:
        halt = result.telemetry.get("budget_stop_reason")
        if halt in {"USAGE_BUDGET_EXHAUSTED", "USAGE_UNOBSERVED"}:
            return str(halt)
        if any(item.get("state") == "requested" for item in result.followups):
            return "Novel actionable gaps remain and are preserved as FOLLOWUP_REQUIRED."
        if any(item["state"] in {"inaccessible", "failed"} for item in result.coverage):
            return "No currently useful action remains; inaccessible or failed corpus items are preserved."
        if result.evidence and all(item["disposition"] == "unknown" for item in result.evidence):
            return "No retained evidence can currently resolve the claims; result is UNKNOWN."
        return "Every promoted branch reached a terminal state and no novel useful next action remains."

    def _emit(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        event_id: str | None = None,
    ) -> str:
        result = self._active_result
        run_id = result.run_id if result is not None else str(payload.get("run_id", "bootstrap"))
        semantic_id = semantic_event_id(run_id, event_type, payload)
        assigned = event_id or semantic_id
        if result is not None:
            for existing in result.journal_events:
                existing_semantic_id = semantic_event_id(
                    run_id,
                    event_type,
                    existing.get("payload", {}),
                )
                same_semantic_event = (
                    existing.get("event_type") == event_type
                    and existing_semantic_id == semantic_id
                )
                if existing.get("event_id") == assigned or (
                    event_id is None and same_semantic_event
                ):
                    if not same_semantic_event:
                        raise ControllerError("DUPLICATE_EVENT_ID", assigned)
                    # This exact transition is already represented by the
                    # checkpoint. Re-emitting it during recovery is a no-op,
                    # including for archives that predate semantic IDs.
                    return str(existing["event_id"])
        event = {
            "event_id": assigned,
            "event_type": event_type,
            "occurred_at": _utc_now(),
            "payload": deepcopy(dict(payload)),
        }
        if self.event_sink is not None:
            try:
                persisted = self.event_sink(event_type, event["payload"], assigned)
            except TypeError:
                persisted = self.event_sink(event_type, event["payload"])
            if isinstance(persisted, Mapping) and persisted.get("event_id"):
                assigned = str(persisted["event_id"])
                event["event_id"] = assigned
                persisted_payload = persisted.get("payload")
                if (
                    persisted.get("event_type") != event_type
                    or not isinstance(persisted_payload, Mapping)
                    or semantic_event_id(run_id, event_type, persisted_payload)
                    != semantic_id
                ):
                    raise ControllerError("EVENT_REPLAY_MISMATCH", assigned)
                # When the journal was one fsync ahead of the checkpoint, its
                # original wall-clock payload is canonical for reconstruction.
                event["payload"] = deepcopy(dict(persisted_payload))
                if persisted.get("occurred_at"):
                    event["occurred_at"] = str(persisted["occurred_at"])
        if result is not None:
            if any(row["event_id"] == assigned for row in result.journal_events):
                raise ControllerError("DUPLICATE_EVENT_ID", assigned)
            result.journal_events.append(event)
        return assigned

    def _checkpoint(self, result: ControllerResult) -> None:
        if "search_plan" in result.request:
            if result.state in TERMINAL_STATES and "web_followup" not in result.telemetry:
                self._prepare_lineage(result)
                result.telemetry["web_followup"] = freeze_manifest(result)
            block = result.telemetry.get("web_followup")
            if isinstance(block, dict):
                halt = result.telemetry.get("budget_stop_reason")
                cancelled = result.state == "CANCELLED"
                if halt or cancelled:
                    for target in block["targets"].values():
                        if target["outcome"] == "pending":
                            target["outcome"] = "cancelled" if cancelled else "skipped_budget"
                            target["failure_code"] = "RUN_CANCELLED" if cancelled else halt
                update_web_followup(result)
        if self.checkpoint_sink is not None:
            self.checkpoint_sink(result.checkpoint())


__all__ = [
    "ControllerError",
    "ControllerResult",
    "DynamicAttempt",
    "DynamicBranch",
    "ResearchController",
    "TERMINAL_STATES",
]
