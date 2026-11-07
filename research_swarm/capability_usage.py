"""Derived capability_usage for run receipts and campaign audit.

Call counts for native tools come from ``sources_by_origin.tool_calls`` (or
``tool_call_counts`` when that summary is absent). Tool policy details stay on
``tool_policy``. This module does not recount those fields.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .archive import ArchiveError, RunArchive, sha256_bytes
from .source_origin import ORIGIN_CLASSES, NATIVE_TOOL_CALL_ORDER, tool_call_counts
from .tool_policy import (
    NATIVE_RESEARCH_TOOLS,
    applied_native_tools,
    dispatched_tool_contracts,
)


CAPABILITY_USAGE_SCHEMA = "capability-usage.v1"
CAMPAIGN_AUDIT_SCHEMA = "campaign-audit.v1"
PAPER_SEARCH_CAPABILITY = "paper-search"


class CapabilityAuditError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")

_ANSWERED_INPUT_STATES = frozenset({"BOUND", "CONSUMED"})
_TABLE_CAPABILITIES = (
    "WebFetch",
    "WebSearch",
    "XSearch",
    PAPER_SEARCH_CAPABILITY,
    "branch_proposals",
    "continue_research",
    "owner_questions",
    "tool_policy",
    "AUTO",
    "pdf_local",
    "TEAM",
)


def _tool_name(value: Any) -> str:
    name = str(value or "").strip()
    if name.startswith("MCPTool(") and name.endswith(")"):
        name = name[len("MCPTool(") : -1].strip()
    return name


def is_paper_search_tool(name: Any) -> bool:
    return "paper-search-mcp" in _tool_name(name).casefold()


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _request_of(result: Mapping[str, Any]) -> dict[str, Any]:
    return _mapping(result.get("request"))


def _events_of(result: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = result.get("journal_events") or result.get("events") or []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, Mapping)]


def _http_urls(value: Any, *, found: list[str] | None = None) -> list[str]:
    """Collect http(s) URLs from a search-result payload without fetching them."""

    acc = found if found is not None else []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("http://") or text.startswith("https://"):
            acc.append(text.split()[0].rstrip("),]}'\""))
        return acc
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).casefold() in {"url", "href", "link", "uri"} and isinstance(child, str):
                _http_urls(child, found=acc)
            else:
                _http_urls(child, found=acc)
        return acc
    if isinstance(value, list):
        for child in value:
            _http_urls(child, found=acc)
    return acc


def search_result_urls_seen(result: Mapping[str, Any]) -> int:
    """Unique URLs returned by WebSearch/XSearch before any fetch."""

    seen: set[str] = set()
    for receipt in _receipts_of(result):
        for row in receipt.get("tool_receipts") or []:
            if not isinstance(row, Mapping):
                continue
            name = str(row.get("tool_name") or "")
            if name not in {"WebSearch", "XSearch"}:
                continue
            listed = row.get("result_urls")
            if isinstance(listed, list):
                for item in listed:
                    if isinstance(item, str) and item.startswith("http"):
                        seen.add(item.strip())
            for url in _http_urls(row.get("result")):
                seen.add(url)
    return len(seen)


def _receipts_of(result: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = result.get("provider_receipts") or []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, Mapping)]


def _native_call_counts(
    result: Mapping[str, Any],
    sources_by_origin: Mapping[str, Any] | None,
) -> dict[str, int]:
    origin = _mapping(sources_by_origin)
    existing = origin.get("tool_calls")
    if isinstance(existing, Mapping):
        return {
            name: int(existing.get(name) or 0) for name in NATIVE_TOOL_CALL_ORDER
        }
    return tool_call_counts(
        journal_events=_events_of(result),
        provider_receipts=_receipts_of(result),
    )


def _paper_search_calls(result: Mapping[str, Any]) -> int:
    count = 0
    found = False
    for event in _events_of(result):
        if event.get("event_type") != "tool_called":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if is_paper_search_tool(payload.get("tool_name")):
            count += 1
            found = True
    if found:
        return count
    for receipt in _receipts_of(result):
        for row in receipt.get("tool_receipts") or []:
            if isinstance(row, Mapping) and is_paper_search_tool(row.get("tool_name")):
                count += 1
    return count


def _dominant_contract(receipts: Sequence[Mapping[str, Any]]) -> str:
    """Widest contract the run actually dispatched; NONE when it dispatched none.

    A run with no provider receipt reached no tool at all, so it reports NONE
    rather than the WEB the request would have allowed (issue #124).
    """

    contracts = dispatched_tool_contracts(receipts)
    if "WEB" in contracts:
        return "WEB"
    if "ASSIGNED" in contracts:
        return "ASSIGNED"
    return "NONE"


def _retained_by_tool(result: Mapping[str, Any]) -> tuple[dict[str, int], int]:
    counts = {name: 0 for name in NATIVE_RESEARCH_TOOLS}
    paper = 0
    artifacts = result.get("retained_artifacts") or []
    if not isinstance(artifacts, list):
        return counts, paper
    for artifact in artifacts:
        if not isinstance(artifact, Mapping):
            continue
        name = _tool_name(artifact.get("tool_name"))
        if name in counts:
            counts[name] += 1
        elif is_paper_search_tool(name):
            paper += 1
    return counts, paper


def _is_pdf_local(source: Mapping[str, Any]) -> bool:
    media = str(source.get("media_type") or "").casefold()
    if "pdf" in media:
        return True
    for key in ("url", "path", "canonical_path", "raw_path"):
        value = source.get(key)
        if isinstance(value, str) and value.casefold().rstrip("/").endswith(".pdf"):
            return True
    return False


def _source_kinds(
    result: Mapping[str, Any],
    sources_by_origin: Mapping[str, Any] | None,
    request: Mapping[str, Any],
) -> dict[str, bool]:
    origin = _mapping(sources_by_origin)
    kinds = {
        name: int(_mapping(origin.get(name)).get("retained") or 0) > 0
        for name in ORIGIN_CLASSES
    }
    pdf = False
    for source in result.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        if source.get("access_state") and source.get("access_state") != "retrieved":
            continue
        if source.get("origin") in ORIGIN_CLASSES:
            kinds[str(source["origin"])] = True
        if _is_pdf_local(source):
            pdf = True
    for artifact in result.get("retained_artifacts") or []:
        if isinstance(artifact, Mapping) and _is_pdf_local(artifact):
            pdf = True
    for raw in request.get("local_sources") or []:
        if isinstance(raw, str) and raw.casefold().rstrip("/").endswith(".pdf"):
            pdf = True
    kinds["pdf_local"] = pdf
    return kinds


def _proposal_counts(result: Mapping[str, Any]) -> dict[str, Any]:
    emitted = 0
    outputs = result.get("attempt_outputs")
    if isinstance(outputs, Mapping):
        for output in outputs.values():
            if not isinstance(output, Mapping):
                continue
            proposals = output.get("branch_proposals")
            if isinstance(proposals, list):
                emitted += len(proposals)
    executed = 0
    for event in _events_of(result):
        if event.get("event_type") == "branch_promoted":
            executed += 1
    skipped = max(0, emitted - executed)
    payload: dict[str, Any] = {
        "emitted": emitted,
        "executed": executed,
        "skipped": skipped,
    }
    warnings = result.get("warnings") or []
    if (
        executed == 0
        and emitted > 0
        and any(
            isinstance(item, str) and "ignored worker branch_proposals" in item
            for item in warnings
        )
    ):
        payload["skipped_reason"] = "CLIENT_SELECTED"
    return payload


def _owner_questions(result: Mapping[str, Any]) -> dict[str, int]:
    pending = result.get("pending_input_requests")
    if isinstance(pending, list) and pending:
        asked = 0
        answered = 0
        for row in pending:
            if not isinstance(row, Mapping):
                continue
            asked += 1
            if str(row.get("state") or "").upper() in _ANSWERED_INPUT_STATES:
                answered += 1
        return {"asked": asked, "answered": answered}
    asked_ids: set[str] = set()
    answered_ids: set[str] = set()
    for event in _events_of(result):
        payload = event.get("payload")
        request_id = (
            str(payload.get("request_id") or "")
            if isinstance(payload, Mapping)
            else ""
        )
        event_type = event.get("event_type")
        if event_type == "research_input_requested":
            asked_ids.add(request_id or f"anon:{len(asked_ids)}")
        elif event_type in {"research_input_bound", "research_input_consumed"} and request_id:
            answered_ids.add(request_id)
    return {"asked": len(asked_ids), "answered": len(answered_ids)}


def _requested_mode(request: Mapping[str, Any]) -> str:
    requested = str(request.get("mode") or "AUTO").upper()
    if requested == "BATCH":
        return "BATCHES"
    return requested


def derive_capability_usage(
    *,
    result: Mapping[str, Any],
    sources_by_origin: Mapping[str, Any] | None = None,
    tool_policy: Mapping[str, Any] | None = None,
    mode_resolution: Mapping[str, Any] | None = None,
    continuation_of: str | None = None,
    derived_from_events: bool = False,
) -> dict[str, Any]:
    """Build the receipt block from artifacts the run already stored."""

    request = _request_of(result)
    origin = sources_by_origin
    if not isinstance(origin, Mapping):
        origin = _mapping(result.get("sources_by_origin"))
    policy = tool_policy
    if policy is None:
        raw_policy = request.get("tool_policy")
        policy = raw_policy if isinstance(raw_policy, Mapping) else None
    resolution = mode_resolution
    if resolution is None:
        raw_resolution = result.get("mode_resolution")
        resolution = raw_resolution if isinstance(raw_resolution, Mapping) else None

    receipts = _receipts_of(result)
    contract = _dominant_contract(receipts)
    authorized = set(applied_native_tools(policy, provider_receipts=receipts))
    calls = _native_call_counts(result, origin)
    retained, paper_retained = _retained_by_tool(result)
    tools: dict[str, Any] = {}
    for name in NATIVE_RESEARCH_TOOLS:
        tool_calls = int(calls.get(name) or 0)
        tools[name] = {
            "authorized": name in authorized,
            "used": tool_calls > 0,
            "calls": tool_calls,
            "retained_sources": int(retained.get(name) or 0),
        }

    requested = _requested_mode(request)
    effective = str(_mapping(resolution).get("effective") or requested)
    paper_calls = _paper_search_calls(result)
    prior_used = bool(result.get("prior_research_record")) or bool(continuation_of)
    block: dict[str, Any] = {
        "schema_version": CAPABILITY_USAGE_SCHEMA,
        "tools": tools,
        "paper_search": {
            "authorized": contract == "WEB",
            "calls": paper_calls,
            "used": paper_calls > 0,
            "retained_sources": paper_retained,
        },
        "branch_proposals": _proposal_counts(result),
        "prior_rounds": {
            "available": True,
            "used": prior_used,
            "continuation_of": continuation_of,
            "depth": 1 if prior_used else 0,
        },
        "owner_questions": _owner_questions(result),
        "tool_policy_applied": bool(policy),
        "mode": {
            "requested": requested,
            "effective": effective,
            "auto_used": requested == "AUTO" and not resolution,
        },
        "source_kinds": _source_kinds(result, origin, request),
        "team_topology": {
            "designed": True,
            "available": str(result.get("executed_topology") or effective).upper() == "TEAM",
            "used": False,
        },
        "search_result_urls_seen": search_result_urls_seen(result),
    }
    board = _mapping(result.get("team_board"))
    if block["team_topology"]["available"]:
        block["team_topology"]["used"] = int(board.get("entry_count") or 0) > 0
    if derived_from_events:
        block["derived_from_events"] = True
    from .roster_delivery import derive_roster_delivery

    existing = result.get("roster_delivery")
    if isinstance(existing, Mapping) and "lost_members" in existing:
        block["roster_delivery"] = dict(existing)
    else:
        block["roster_delivery"] = derive_roster_delivery(result)
    return block


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def iter_archive_events(archive: RunArchive) -> list[dict[str, Any]]:
    path = archive.events_path
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _merge_controller_result(archive: RunArchive, result: dict[str, Any]) -> None:
    path = archive.path / "final" / "controller-result.v1.json"
    loaded = _load_json(path)
    if not isinstance(loaded, Mapping):
        return
    for key in (
        "attempt_outputs",
        "pending_input_requests",
        "retained_artifacts",
        "sources",
        "prior_research_record",
        "warnings",
        "selection_mode",
        "provider_receipts",
        "journal_events",
        "request",
        "executed_topology",
        "team_board",
    ):
        if key not in result and loaded.get(key) is not None:
            result[key] = loaded[key]


def team_board_snapshot(archive: RunArchive) -> dict[str, Any] | None:
    """Bind observed board posts to their bytes; this does not prove reads."""

    from .team_board_mcp_server import TEAM_BOARD_RELATIVE_PATH, parse_coverage_entries

    try:
        path = archive._safe_relative(TEAM_BOARD_RELATIVE_PATH)
        if not path.is_file():
            return None
        if any(archive._is_link_or_reparse(item) for item in (path.parent, path)):
            raise ValueError("board path is a link or reparse point")
        content = path.read_bytes()
        rows = parse_coverage_entries(content)
    except (ArchiveError, OSError, ValueError) as exc:
        raise CapabilityAuditError("TEAM_BOARD_INVALID", "coverage board cannot be read safely") from exc
    return {
        "path": TEAM_BOARD_RELATIVE_PATH,
        "sha256": sha256_bytes(content),
        "entry_count": len(rows),
        "posting_member_count": len({row["member_id"] for row in rows}),
    }


def capability_usage_for_archive(archive: RunArchive) -> dict[str, Any]:
    """Return the sealed block, or derive it from events and mark the fallback."""

    receipt_path = archive.path / "final" / "run-receipt.v1.json"
    receipt = _load_json(receipt_path)
    if not isinstance(receipt, Mapping):
        receipt = {}
    existing = receipt.get("capability_usage")
    if isinstance(existing, Mapping) and existing.get("schema_version") == CAPABILITY_USAGE_SCHEMA:
        return dict(existing)

    request = _load_json(archive.path / "request.v1.json")
    result: dict[str, Any] = {
        "request": request if isinstance(request, Mapping) else {},
        "sources_by_origin": receipt.get("sources_by_origin"),
        "mode_resolution": receipt.get("mode_resolution"),
        "provider_receipts": receipt.get("provider_receipts") or [],
        "journal_events": iter_archive_events(archive),
    }
    _merge_controller_result(archive, result)
    if "team_board" not in result and (board := team_board_snapshot(archive)) is not None:
        result["team_board"] = board
    if result.get("journal_events"):
        # Event journal is the fallback source of truth for old runs.
        pass
    continuation = None
    manifest = _load_json(archive.path / "manifest.v1.json")
    if isinstance(manifest, Mapping) and manifest.get("continuation_of"):
        continuation = str(manifest["continuation_of"])
    return derive_capability_usage(
        result=result,
        sources_by_origin=receipt.get("sources_by_origin")
        if isinstance(receipt.get("sources_by_origin"), Mapping)
        else None,
        tool_policy=receipt.get("tool_policy")
        if isinstance(receipt.get("tool_policy"), Mapping)
        else None,
        mode_resolution=receipt.get("mode_resolution")
        if isinstance(receipt.get("mode_resolution"), Mapping)
        else None,
        continuation_of=continuation,
        derived_from_events=True,
    )


def _run_used(capability: str, block: Mapping[str, Any]) -> tuple[bool, int]:
    if capability in NATIVE_RESEARCH_TOOLS:
        tool = _mapping(block.get("tools")).get(capability)
        row = _mapping(tool)
        return bool(row.get("used")), int(row.get("calls") or 0)
    if capability == PAPER_SEARCH_CAPABILITY:
        row = _mapping(block.get("paper_search"))
        return bool(row.get("used")), int(row.get("calls") or 0)
    if capability == "branch_proposals":
        row = _mapping(block.get("branch_proposals"))
        return int(row.get("executed") or 0) > 0, int(row.get("executed") or 0)
    if capability == "continue_research":
        row = _mapping(block.get("prior_rounds"))
        return bool(row.get("used")), 1 if row.get("used") else 0
    if capability == "owner_questions":
        row = _mapping(block.get("owner_questions"))
        asked = int(row.get("asked") or 0)
        return asked > 0, asked
    if capability == "tool_policy":
        used = bool(block.get("tool_policy_applied"))
        return used, 1 if used else 0
    if capability == "AUTO":
        used = bool(_mapping(block.get("mode")).get("auto_used"))
        return used, 1 if used else 0
    if capability == "pdf_local":
        used = bool(_mapping(block.get("source_kinds")).get("pdf_local"))
        return used, 1 if used else 0
    if capability == "TEAM":
        used = bool(_mapping(block.get("team_topology")).get("used"))
        return used, 1 if used else 0
    return False, 0


def _run_authorized(capability: str, block: Mapping[str, Any]) -> bool:
    if capability in NATIVE_RESEARCH_TOOLS:
        return bool(_mapping(_mapping(block.get("tools")).get(capability)).get("authorized"))
    if capability == PAPER_SEARCH_CAPABILITY:
        return bool(_mapping(block.get("paper_search")).get("authorized"))
    if capability == "TEAM":
        return bool(_mapping(block.get("team_topology")).get("available"))
    if capability == "branch_proposals":
        return True
    if capability == "continue_research":
        return bool(_mapping(block.get("prior_rounds")).get("available", True))
    return True


def _used_column(capability: str, calls: int, used_runs: int, authorised_runs: int) -> str:
    if capability in NATIVE_RESEARCH_TOOLS or capability == PAPER_SEARCH_CAPABILITY:
        return f"{calls} calls ({used_runs} runs)"
    if capability == "branch_proposals":
        return f"{calls} executed ({used_runs} runs)"
    if capability == "TEAM":
        if authorised_runs == 0:
            return "not built"
        return f"{used_runs}/{authorised_runs} runs"
    return f"{used_runs}/{authorised_runs} runs"


def format_audit_table(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| capability | authorised | used |",
        "|---|---|---|",
    ]
    for row in rows:
        authorised = f"{row['authorised_runs']}/{row['run_count']}"
        if row["capability"] == "TEAM" and row["authorised_runs"] == 0:
            authorised = f"0/{row['run_count']} (not built)"
        lines.append(
            f"| {row['capability']} | {authorised} | {row['used_column']} |"
        )
    return "\n".join(lines)


def aggregate_capability_usage(
    run_blocks: Sequence[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    run_count = len(run_blocks)
    rows: list[dict[str, Any]] = []
    unused: list[dict[str, Any]] = []
    for capability in _TABLE_CAPABILITIES:
        authorised_ids: list[str] = []
        used_ids: list[str] = []
        calls = 0
        for run_id, block in run_blocks:
            if _run_authorized(capability, block):
                authorised_ids.append(run_id)
            used, amount = _run_used(capability, block)
            if used:
                used_ids.append(run_id)
                calls += amount
        authorised_runs = len(authorised_ids)
        used_runs = len(used_ids)
        row = {
            "capability": capability,
            "run_count": run_count,
            "authorised_runs": authorised_runs,
            "authorised_run_ids": authorised_ids,
            "used_runs": used_runs,
            "used_run_ids": used_ids,
            "calls": calls,
            "used_column": _used_column(
                capability, calls, used_runs, authorised_runs
            ),
        }
        rows.append(row)
        if authorised_ids and not used_ids and capability != "TEAM":
            unused.append(
                {
                    "capability": capability,
                    "authorised_run_ids": authorised_ids,
                    "used_run_ids": [],
                }
            )
    return {
        "schema_version": CAMPAIGN_AUDIT_SCHEMA,
        "run_count": run_count,
        "rows": rows,
        "unused_capabilities": unused,
        "table": format_audit_table(rows),
        "runs": [
            {
                "run_id": run_id,
                "capability_usage": dict(block),
                "derived_from_events": bool(block.get("derived_from_events")),
            }
            for run_id, block in run_blocks
        ],
    }


def _created_at(record: Any) -> str:
    if isinstance(record, Mapping):
        return str(record.get("created_at") or "")
    return str(getattr(record, "created_at", "") or "")


def _record_state(record: Any) -> str:
    if isinstance(record, Mapping):
        return str(record.get("state") or "").upper()
    state = getattr(record, "state", "")
    return str(getattr(state, "value", state) or "").upper()


def _record_id(record: Any) -> str:
    if isinstance(record, Mapping):
        return str(record.get("run_id") or "")
    return str(getattr(record, "run_id", "") or "")


def collect_audit_run_ids(
    catalogs: Sequence[Any],
    *,
    run_ids: Sequence[str] = (),
    state: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> tuple[list[str], dict[str, Any], list[dict[str, str]]]:
    """Resolve run ids from explicit arguments or a catalog filter."""

    warnings: list[dict[str, str]] = []
    catalog_by_id: dict[str, Any] = {}
    if run_ids:
        missing: list[str] = []
        for run_id in run_ids:
            found = None
            for catalog in catalogs:
                try:
                    catalog.get_run(run_id)
                except Exception:
                    continue
                found = catalog
                break
            if found is None:
                missing.append(run_id)
            else:
                catalog_by_id[run_id] = found
        if missing:
            raise CapabilityAuditError(
                "RUN_NOT_FOUND",
                "unknown run_id(s): " + ", ".join(missing),
            )
        return list(run_ids), catalog_by_id, warnings

    if not state and not since and not until:
        raise CapabilityAuditError(
            "AUDIT_SCOPE_REQUIRED",
            "pass run ids or a catalog filter (--state, --since, --until)",
        )

    wanted_state = state.upper() if state else None
    selected: list[str] = []
    seen: set[str] = set()
    for catalog in catalogs:
        try:
            records = catalog.list_runs(limit=min(1000, max(limit, 1)))
        except Exception as exc:
            warnings.append({"root": str(getattr(catalog, "root", "")), "reason": str(exc)})
            continue
        for record in records:
            run_id = _record_id(record)
            if not run_id or run_id in seen:
                continue
            if wanted_state and _record_state(record) != wanted_state:
                continue
            created = _created_at(record)
            if since and created < since:
                continue
            if until and created >= until:
                continue
            seen.add(run_id)
            selected.append(run_id)
            catalog_by_id[run_id] = catalog
            if len(selected) >= limit:
                return selected, catalog_by_id, warnings
    return selected, catalog_by_id, warnings


def audit_capability_usage(
    catalogs: Sequence[Any],
    *,
    run_ids: Sequence[str] = (),
    state: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    selected, catalog_by_id, warnings = collect_audit_run_ids(
        catalogs,
        run_ids=run_ids,
        state=state,
        since=since,
        until=until,
        limit=limit,
    )
    blocks: list[tuple[str, dict[str, Any]]] = []
    skipped: list[dict[str, str]] = []
    for run_id in selected:
        catalog = catalog_by_id[run_id]
        archive = catalog.archive(run_id)
        receipt_path = archive.path / "final" / "run-receipt.v1.json"
        if not receipt_path.is_file():
            skipped.append({"run_id": run_id, "reason": "run-receipt.v1.json missing"})
            continue
        blocks.append((run_id, capability_usage_for_archive(archive)))
    if not blocks:
        raise CapabilityAuditError(
            "AUDIT_NO_RECEIPTS",
            "no sealed run-receipt.v1.json documents in the audit scope",
        )
    payload = aggregate_capability_usage(blocks)
    payload["warnings"] = warnings
    payload["skipped"] = skipped
    return payload
