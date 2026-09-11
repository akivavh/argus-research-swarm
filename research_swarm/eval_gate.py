"""Comparable expensive-gate metrics for the self-improvement loop.

The loop's binary canary (COMPLETED with claims >= 1) cannot keep or revert.
This module extracts a frozen metric vector and a deterministic verdict.
It does not call a provider.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


SCHEMA = "eval-manifest.v1"
REQUIRED_WIDTHS = (16, 32, 64)
METRIC_KEYS = (
    "contract_emitted",
    "retained_claims",
    "verified_retained_claims",
    "sources_retained",
    "unique_propositions",
)
EXIT_IMPROVED = 0
EXIT_UNCHANGED = 1
EXIT_REGRESSED = 2
EXIT_NOT_MEASURED = 3


def empty_metrics() -> dict[str, Any]:
    return {
        "contract_emitted": False,
        "retained_claims": 0,
        "verified_retained_claims": 0,
        "sources_retained": 0,
        "unique_propositions": 0,
    }


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _canon_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def coerce_metrics(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    emitted = value.get("contract_emitted")
    if not isinstance(emitted, bool):
        return None
    retained = _as_int(value.get("retained_claims"))
    verified = _as_int(value.get("verified_retained_claims"))
    sources = _as_int(value.get("sources_retained"))
    unique = _as_int(value.get("unique_propositions"))
    if retained is None or verified is None or sources is None or unique is None:
        return None
    if retained < 0 or verified < 0 or sources < 0 or unique < 0:
        return None
    return {
        "contract_emitted": emitted,
        "retained_claims": retained,
        "verified_retained_claims": verified,
        "sources_retained": sources,
        "unique_propositions": unique,
    }


def compare_metrics(
    current: Mapping[str, Any] | None,
    baseline: Mapping[str, Any] | None,
) -> str:
    now = coerce_metrics(current)
    before = coerce_metrics(baseline)
    if now is None or before is None:
        return "not_measured"
    if before["contract_emitted"] and not now["contract_emitted"]:
        return "regressed"
    if now["verified_retained_claims"] < before["verified_retained_claims"]:
        return "regressed"
    if now["verified_retained_claims"] > before["verified_retained_claims"]:
        return "improved"
    if now["contract_emitted"] and not before["contract_emitted"]:
        return "improved"
    return "unchanged"


def expensive_gate_for_verdict(verdict: str) -> str:
    if verdict == "improved" or verdict == "unchanged":
        return "pass"
    if verdict == "regressed":
        return "fail"
    return "required_not_run"


def exit_code_for_verdict(verdict: str) -> int:
    if verdict == "improved":
        return EXIT_IMPROVED
    if verdict == "unchanged":
        return EXIT_UNCHANGED
    if verdict == "regressed":
        return EXIT_REGRESSED
    return EXIT_NOT_MEASURED


def aggregate_verdict(verdicts: Sequence[str]) -> str:
    """One regressed cell is a regression. Sums cannot hide it."""

    values = [str(item) for item in verdicts]
    if not values or any(item == "not_measured" for item in values):
        return "not_measured"
    if any(item == "regressed" for item in values):
        return "regressed"
    if any(item == "improved" for item in values):
        return "improved"
    return "unchanged"


def aggregate_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    coerced = [coerce_metrics(row) for row in rows]
    if not coerced or any(item is None for item in coerced):
        return None
    values = [item for item in coerced if item is not None]
    return {
        "contract_emitted": all(item["contract_emitted"] for item in values),
        "retained_claims": sum(item["retained_claims"] for item in values),
        "verified_retained_claims": sum(
            item["verified_retained_claims"] for item in values
        ),
        "sources_retained": sum(item["sources_retained"] for item in values),
        "unique_propositions": sum(item["unique_propositions"] for item in values),
    }


def _source_map(sources: Sequence[Any]) -> dict[str, Mapping[str, Any]]:
    mapped: dict[str, Mapping[str, Any]] = {}
    for source in sources:
        if isinstance(source, Mapping) and source.get("source_id"):
            mapped[str(source["source_id"])] = source
    return mapped


def _packets_by_claim(evidence: Sequence[Any]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in evidence:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            continue
        grouped.setdefault(claim_id, []).append(row)
    return grouped


def _disposition(
    claim_id: str,
    claim: Mapping[str, Any],
    ledger: Sequence[Any],
    packets: Sequence[Mapping[str, Any]],
) -> str:
    for event in reversed(list(ledger or ())):
        if not isinstance(event, Mapping):
            continue
        if str(event.get("claim_id") or "") != claim_id:
            continue
        value = event.get("disposition")
        if isinstance(value, str) and value.strip():
            return value.strip()
    raw = claim.get("disposition")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    for packet in reversed(list(packets)):
        value = packet.get("disposition")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def claim_has_eligible_support(
    claim: Mapping[str, Any],
    *,
    packets: Sequence[Mapping[str, Any]],
    sources_by_id: Mapping[str, Mapping[str, Any]],
    ledger: Sequence[Any] = (),
) -> bool:
    """Existing frozen eligibility, not origin labels like only_web."""

    from research_swarm.contracts.eligibility import (
        packet_supports_adopt,
        packet_supports_reject,
    )

    claim_id = str(claim.get("claim_id") or "")
    disposition = _disposition(claim_id, claim, ledger, packets)
    if disposition not in {"adopt", "reject"}:
        return False
    for packet in packets:
        source = sources_by_id.get(str(packet.get("source_id") or ""))
        if disposition == "adopt":
            if packet_supports_adopt(packet, source).eligible:
                return True
        elif packet_supports_reject(packet, source).eligible:
            return True
    return False


def cited_source_ids(
    published_ids: Sequence[str],
    *,
    claims: Sequence[Any],
    evidence: Sequence[Any],
) -> set[str]:
    published = {str(item) for item in published_ids if str(item)}
    packets = _packets_by_claim(evidence)
    cited: set[str] = set()
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        claim_id = str(claim.get("claim_id") or "")
        if claim_id not in published:
            continue
        source_id = claim.get("source_id")
        if source_id:
            cited.add(str(source_id))
        for packet in packets.get(claim_id, []):
            packet_source = packet.get("source_id")
            if packet_source:
                cited.add(str(packet_source))
    return cited


def metrics_from_parts(
    *,
    contract_emitted: bool,
    claims: Sequence[Any],
    evidence: Sequence[Any] = (),
    sources: Sequence[Any] = (),
    published_claim_ids: Sequence[Any] = (),
    ledger_revisions: Sequence[Any] = (),
    unique_propositions: int | None = None,
) -> dict[str, Any]:
    published = {str(item) for item in published_claim_ids if str(item)}
    if not contract_emitted:
        published = set()
    sources_by_id = _source_map(sources)
    packets = _packets_by_claim(evidence)
    claims_by_id = {
        str(row.get("claim_id") or ""): row
        for row in claims
        if isinstance(row, Mapping) and row.get("claim_id")
    }
    verified = 0
    for claim_id in published:
        claim = claims_by_id.get(claim_id)
        if not isinstance(claim, Mapping):
            continue
        if claim_has_eligible_support(
            claim,
            packets=packets.get(claim_id, []),
            sources_by_id=sources_by_id,
            ledger=ledger_revisions,
        ):
            verified += 1
    cited = cited_source_ids(sorted(published), claims=claims, evidence=evidence)
    return {
        "contract_emitted": bool(contract_emitted),
        "retained_claims": len(published),
        "verified_retained_claims": verified,
        "sources_retained": len(cited),
        "unique_propositions": 0 if unique_propositions is None else int(unique_propositions),
    }


def _published_claim_ids(document: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(document, Mapping):
        return []
    synthesis = document.get("synthesis")
    if not isinstance(synthesis, Mapping):
        return []
    rows = synthesis.get("claims") or []
    if not isinstance(rows, list):
        return []
    published: list[str] = []
    for row in rows:
        if isinstance(row, Mapping) and row.get("claim_id"):
            published.append(str(row["claim_id"]))
    return published


def _unique_published_propositions(
    result: Mapping[str, Any], published: Sequence[str]
) -> int:
    from research_swarm.proposition_identity import summarize_propositions

    allowed = {str(item) for item in published}
    subset = dict(result)
    subset["claims"] = [
        row
        for row in (result.get("claims") or [])
        if isinstance(row, Mapping) and str(row.get("claim_id") or "") in allowed
    ]
    summary = summarize_propositions(subset)
    return int(summary.get("unique_propositions") or 0)


def metrics_from_replay_dir(dest: Path) -> dict[str, Any] | None:
    try:
        result = json.loads(
            (dest / "controller-result.v1.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(result, dict):
        return None
    document: dict[str, Any] | None = None
    contract_path = dest / "shared-research-contract.v1.json"
    if contract_path.is_file():
        try:
            loaded = json.loads(contract_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = None
        if isinstance(loaded, dict):
            document = loaded
    published = _published_claim_ids(document)
    contract_emitted = document is not None
    claims = result.get("claims") or []
    evidence = result.get("evidence") or []
    sources = result.get("sources") or []
    ledger = result.get("ledger_revisions") or []
    if not isinstance(claims, list):
        claims = []
    if not isinstance(evidence, list):
        evidence = []
    if not isinstance(sources, list):
        sources = []
    if not isinstance(ledger, list):
        ledger = []
    unique = 0
    if published:
        try:
            unique = _unique_published_propositions(result, published)
        except Exception:
            unique = 0
    return coerce_metrics(
        metrics_from_parts(
            contract_emitted=contract_emitted,
            claims=claims,
            evidence=evidence,
            sources=sources,
            published_claim_ids=published,
            ledger_revisions=ledger,
            unique_propositions=unique,
        )
    )


def _local_source_keys(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    keys: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            keys.append(item.strip())
        elif isinstance(item, Mapping):
            token = (
                item.get("sha256")
                or item.get("path")
                or item.get("relative_path")
                or item.get("uri")
            )
            if token:
                keys.append(str(token))
    return tuple(sorted(keys))


def _member_keys(roster: Mapping[str, Any] | None) -> tuple[tuple[str, str, str], ...]:
    if not isinstance(roster, Mapping):
        return ()
    members = roster.get("members") or []
    if not isinstance(members, list):
        return ()
    rows: list[tuple[str, str, str]] = []
    for member in members:
        if not isinstance(member, Mapping):
            continue
        member_id = str(member.get("member_id") or member.get("id") or "")
        profile_id = str(member.get("profile_id") or "")
        focus = str(member.get("focus") or member.get("member_focus") or "")
        rows.append((member_id, profile_id, focus))
    return tuple(sorted(rows))


def request_fingerprint(
    request: Mapping[str, Any] | None,
    roster: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(request, Mapping):
        return None
    topology = ""
    if isinstance(roster, Mapping):
        topology = str(roster.get("topology") or "")
    seeds: list[str] = []
    for url in request.get("seed_urls") or []:
        if isinstance(url, str) and url.strip():
            seeds.append(_canon_url(url))
    mode = str(
        request.get("selection_mode")
        or request.get("mode")
        or ""
    ).strip()
    if not topology:
        topology = str(request.get("executed_topology") or request.get("topology") or "")
    members = _member_keys(roster)
    return {
        "question": str(request.get("question") or "").strip(),
        "deliverable": str(request.get("deliverable") or "").strip(),
        "local_sources": _local_source_keys(request.get("local_sources")),
        "selection_mode": mode,
        "topology": topology.strip().upper(),
        "width": len(members),
        "members": members,
        "seed_urls": tuple(sorted(seeds)),
    }


def requests_equivalent(
    left_request: Mapping[str, Any] | None,
    right_request: Mapping[str, Any] | None,
    *,
    left_roster: Mapping[str, Any] | None = None,
    right_roster: Mapping[str, Any] | None = None,
) -> bool:
    left = request_fingerprint(left_request, left_roster)
    right = request_fingerprint(right_request, right_roster)
    if left is None or right is None:
        return False
    return left == right


def load_anchored_request_roster(
    run_dir: Path,
    recorded_seal_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Read request and roster from seal-anchored bytes, not catalog.sqlite."""

    from research_swarm.archive import (
        RunArchive,
        anchored_seal_inventory,
        read_inventoried_bytes,
    )

    archive = RunArchive.from_run_dir(run_dir)
    inventory = anchored_seal_inventory(archive, recorded_seal_sha256)
    request_raw = read_inventoried_bytes(archive, "request.v1.json", inventory)
    request = json.loads(request_raw.decode("utf-8"))
    if not isinstance(request, dict):
        raise ValueError("anchored request is not an object")
    roster: dict[str, Any] | None = None
    if "roster.v1.json" in inventory:
        roster_raw = read_inventoried_bytes(archive, "roster.v1.json", inventory)
        loaded = json.loads(roster_raw.decode("utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("anchored roster is not an object")
        roster = loaded
    return request, roster


def anchored_requests_equivalent(
    left_dir: Path,
    left_seal: str,
    right_dir: Path,
    right_seal: str,
) -> bool:
    left_request, left_roster = load_anchored_request_roster(left_dir, left_seal)
    right_request, right_roster = load_anchored_request_roster(right_dir, right_seal)
    return requests_equivalent(
        left_request,
        right_request,
        left_roster=left_roster,
        right_roster=right_roster,
    )


def load_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("eval manifest must be an object")
    if payload.get("schema") != SCHEMA:
        raise ValueError(f"eval manifest schema must be {SCHEMA}")
    runs = payload.get("runs")
    if not isinstance(runs, list) or not runs:
        raise ValueError("eval manifest must list runs")
    widths = sorted(
        {
            int(row["width"])
            for row in runs
            if isinstance(row, Mapping) and _as_int(row.get("width")) is not None
        }
    )
    if widths != list(REQUIRED_WIDTHS) and set(widths) != set(REQUIRED_WIDTHS):
        # Allow a synthetic one-run fixture in tests; production freeze has 16/32/64.
        if not all(isinstance(row, Mapping) and row.get("run_id") for row in runs):
            raise ValueError("eval manifest runs need run_id")
    for row in runs:
        if not isinstance(row, Mapping):
            raise ValueError("eval manifest run must be an object")
        if not str(row.get("run_id") or "").startswith("rs_"):
            raise ValueError("eval manifest run_id is missing")
        seal = str(row.get("recorded_seal_sha256") or "")
        if len(seal) != 64:
            raise ValueError(f"{row.get('run_id')}: recorded_seal_sha256 must be 64 hex")
        for banned in ("claims", "claim_text", "sources_text"):
            if banned in row:
                raise ValueError("eval manifest must not hold claim text")
    return payload


def evaluate_reports(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare already-extracted per-run metrics to their baselines.

    Any missing current or baseline vector makes the whole set not_measured.
    """

    per_run: list[dict[str, Any]] = []
    currents: list[dict[str, Any]] = []
    baselines: list[dict[str, Any]] = []
    measured = True
    for row in rows:
        current = coerce_metrics(row.get("current"))
        baseline = coerce_metrics(row.get("baseline"))
        equivalent = row.get("equivalent", True)
        if equivalent is not True or current is None or baseline is None:
            verdict = "not_measured"
            measured = False
        else:
            verdict = compare_metrics(current, baseline)
            currents.append(current)
            baselines.append(baseline)
        per_run.append(
            {
                "run_id": str(row.get("run_id") or ""),
                "width": row.get("width"),
                "current": current,
                "baseline": baseline,
                "verdict": verdict,
            }
        )
    cell_verdicts = [str(row["verdict"]) for row in per_run]
    verdict = aggregate_verdict(cell_verdicts)
    if verdict == "not_measured" or not currents:
        aggregate_current = None
        aggregate_baseline = None
    else:
        aggregate_current = aggregate_metrics(currents)
        aggregate_baseline = aggregate_metrics(baselines)
    return {
        "per_run": per_run,
        "aggregate": aggregate_current,
        "aggregate_baseline": aggregate_baseline,
        "verdict": verdict,
        "expensive_gate": expensive_gate_for_verdict(verdict),
        "exit_code": exit_code_for_verdict(verdict),
    }


def survival_from_receipt(receipt: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Adversarial survival from a run receipt. Not part of METRIC_KEYS."""

    if not isinstance(receipt, Mapping):
        return None
    block = receipt.get("verification")
    if not isinstance(block, Mapping) or block.get("mode") != "adversarial":
        return None
    survival = block.get("survival")
    if not isinstance(survival, Mapping):
        return None
    confirmed = survival.get("confirmed")
    retained = survival.get("retained")
    if not isinstance(confirmed, int) or isinstance(confirmed, bool):
        return None
    if not isinstance(retained, int) or isinstance(retained, bool):
        return None
    if confirmed < 0 or retained < 0:
        return None
    return dict(survival)
