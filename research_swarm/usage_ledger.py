"""Per-profile usage ledger derived from sealed runs.

Not a store of record: deleting the per-run cache loses nothing. A client only
counts runs it can see (owner_id / visibility / client_id), so the same
profile can show different numbers to different clients.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .archive import atomic_write, canonical_json
from .roster import canonical_topology_name


ZERO_RUNS_NOTICE = "esta lente no tiene corridas selladas"
CACHE_SCHEMA = "usage-ledger-run-cache.v2"
CACHE_DIRNAME = "usage-ledger-cache"
_KNOWN_ORIGINS = frozenset({"authored_for_run", "registry", "catalog", "unknown"})
_COUNT_FIELDS = (
    "participations",
    "sources_retrieved",
    "sources_inaccessible",
    "exclusive_sources",
    "claims_emitted",
    "claims_kept_by_synthesis",
    "initial_phase_empty",
)


def empty_counts() -> dict[str, Any]:
    return {
        "participations": 0,
        "last_used_at": None,
        "sources_retrieved": 0,
        "sources_inaccessible": 0,
        "exclusive_sources": 0,
        "claims_emitted": 0,
        "claims_kept_by_synthesis": 0,
        "initial_phase_empty": 0,
    }


def empty_ledger() -> dict[str, Any]:
    value = empty_counts()
    value["by_topology"] = {}
    value["by_lens_origin"] = {}
    return value


def empty_summary() -> dict[str, Any]:
    return {
        "participations": 0,
        "claims_kept_by_synthesis": 0,
        "initial_phase_empty": 0,
        "last_used_at": None,
    }


def summarize(ledger: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "participations": int(ledger.get("participations") or 0),
        "claims_kept_by_synthesis": int(ledger.get("claims_kept_by_synthesis") or 0),
        "initial_phase_empty": int(ledger.get("initial_phase_empty") or 0),
        "last_used_at": ledger.get("last_used_at"),
    }


def selection_summary(ledger: Mapping[str, Any]) -> dict[str, Any]:
    row = {
        "participations": int(ledger.get("participations") or 0),
        "claims_kept_by_synthesis": int(ledger.get("claims_kept_by_synthesis") or 0),
        "last_used_at": ledger.get("last_used_at"),
    }
    if row["participations"] == 0:
        row["notice"] = ZERO_RUNS_NOTICE
    return row


def _web_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return None


def _locator(source: Mapping[str, Any]) -> str | None:
    web = _web_url(source.get("url"))
    if web:
        return web
    source_id = source.get("source_id")
    if isinstance(source_id, str) and source_id.strip():
        return source_id.strip()
    return None


def _as_mapping(value: Any) -> dict[str, Any] | None:
    return dict(value) if isinstance(value, Mapping) else None


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _claim_ids(rows: Any, *, branch_id: str) -> set[str]:
    found: set[str] = set()
    if not isinstance(rows, list):
        return found
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if row.get("owner_branch_id") != branch_id:
            continue
        claim_id = row.get("claim_id")
        if isinstance(claim_id, str) and claim_id.strip():
            found.add(claim_id)
    return found


def _synthesis_claim_ids(record: Mapping[str, Any] | None) -> set[str]:
    if record is None:
        return set()
    synthesis = record.get("synthesis")
    if not isinstance(synthesis, Mapping):
        return set()
    rows = synthesis.get("claims")
    if not isinstance(rows, list):
        return set()
    found: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        claim_id = row.get("claim_id")
        if isinstance(claim_id, str) and claim_id.strip():
            found.add(claim_id)
    return found


def _ipe_count(receipt: Mapping[str, Any] | None, profile_id: str) -> int:
    if receipt is None:
        return 0
    counts = receipt.get("initial_phase_empty_by_profile_id")
    if not isinstance(counts, Mapping):
        return 0
    value = counts.get(profile_id)
    return int(value) if isinstance(value, int) and value > 0 else 0


def _lens_origin(member: Mapping[str, Any]) -> str:
    origin = member.get("lens_origin")
    if origin in _KNOWN_ORIGINS and origin != "unknown":
        return str(origin)
    return "unknown"


def contribution_from_artifacts(
    *,
    roster: Mapping[str, Any],
    result: Mapping[str, Any] | None,
    record: Mapping[str, Any] | None,
    receipt: Mapping[str, Any] | None,
    sealed_at: str | None,
) -> list[dict[str, Any]]:
    members = roster.get("members")
    if not isinstance(members, list) or not members:
        return []
    topology = canonical_topology_name(str(roster.get("topology") or "SINGLE"))
    sources = []
    claims = []
    for blob in (result, record):
        if not isinstance(blob, Mapping):
            continue
        if not sources and isinstance(blob.get("sources"), list):
            sources = [row for row in blob["sources"] if isinstance(row, Mapping)]
        if not claims and isinstance(blob.get("claims"), list):
            claims = [row for row in blob["claims"] if isinstance(row, Mapping)]
    kept = _synthesis_claim_ids(record)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for member in members:
        if not isinstance(member, Mapping):
            continue
        profile_id = member.get("profile_id")
        version = member.get("profile_version")
        member_id = member.get("member_id")
        if not isinstance(profile_id, str) or not isinstance(version, str):
            continue
        if not isinstance(member_id, str) or not member_id.strip():
            continue
        grouped.setdefault((profile_id, version), []).append(dict(member))

    retrieved_web_by_member: dict[str, set[str]] = {}
    retrieved_by_member: dict[str, set[str]] = {}
    inaccessible_by_member: dict[str, set[str]] = {}
    claims_by_member: dict[str, set[str]] = {}
    for group in grouped.values():
        for member in group:
            member_id = str(member["member_id"])
            branch_id = f"branch:roster:{member_id}"
            retrieved_web: set[str] = set()
            retrieved: set[str] = set()
            inaccessible: set[str] = set()
            for source in sources:
                if source.get("branch_id") != branch_id:
                    continue
                locator = _locator(source)
                state = source.get("access_state")
                if state == "retrieved":
                    if locator:
                        retrieved.add(locator)
                    web = _web_url(source.get("url"))
                    if web:
                        retrieved_web.add(web)
                elif state == "inaccessible" and locator:
                    inaccessible.add(locator)
            retrieved_web_by_member[member_id] = retrieved_web
            retrieved_by_member[member_id] = retrieved
            inaccessible_by_member[member_id] = inaccessible
            claims_by_member[member_id] = _claim_ids(claims, branch_id=branch_id)

    rows: list[dict[str, Any]] = []
    for (profile_id, version), group in grouped.items():
        own_ids = {str(item["member_id"]) for item in group}
        own_web: set[str] = set()
        own_retrieved: set[str] = set()
        own_inaccessible: set[str] = set()
        own_claims: set[str] = set()
        for member_id in own_ids:
            own_web |= retrieved_web_by_member.get(member_id, set())
            own_retrieved |= retrieved_by_member.get(member_id, set())
            own_inaccessible |= inaccessible_by_member.get(member_id, set())
            own_claims |= claims_by_member.get(member_id, set())
        sibling_web: set[str] = set()
        for member_id, urls in retrieved_web_by_member.items():
            if member_id not in own_ids:
                sibling_web |= urls
        origin = _lens_origin(group[0])
        rows.append(
            {
                "profile_id": profile_id,
                "profile_version": version,
                "lens_origin": origin,
                "topology": topology,
                "sealed_at": sealed_at,
                "sources_retrieved": len(own_retrieved),
                "sources_inaccessible": len(own_inaccessible - own_retrieved),
                "exclusive_sources": len(own_web - sibling_web),
                "claims_emitted": len(own_claims),
                "claims_kept_by_synthesis": len(own_claims & kept),
                "initial_phase_empty": _ipe_count(receipt, profile_id),
            }
        )
    return rows


def _max_timestamp(left: str | None, right: str | None) -> str | None:
    if left is None:
        return right
    if right is None:
        return left
    return right if right > left else left


def _add_into(target: dict[str, Any], contribution: Mapping[str, Any]) -> None:
    target["participations"] = int(target.get("participations") or 0) + 1
    target["last_used_at"] = _max_timestamp(
        target.get("last_used_at") if isinstance(target.get("last_used_at"), str) else None,
        contribution.get("sealed_at") if isinstance(contribution.get("sealed_at"), str) else None,
    )
    for field in _COUNT_FIELDS:
        if field == "participations":
            continue
        target[field] = int(target.get(field) or 0) + int(contribution.get(field) or 0)


def _ensure_bucket(store: dict[str, Any], key: str) -> dict[str, Any]:
    bucket = store.get(key)
    if not isinstance(bucket, dict):
        bucket = empty_counts()
        store[key] = bucket
    return bucket


def _new_ledger() -> dict[str, Any]:
    return empty_ledger()


def _apply_contribution(index: dict[tuple[str, str], dict[str, Any]], row: Mapping[str, Any]) -> None:
    profile_id = row.get("profile_id")
    version = row.get("profile_version")
    if not isinstance(profile_id, str) or not isinstance(version, str):
        return
    ledger = index.setdefault((profile_id, version), _new_ledger())
    _add_into(ledger, row)
    topology = str(row.get("topology") or "SINGLE")
    _add_into(_ensure_bucket(ledger["by_topology"], topology), row)
    origin = str(row.get("lens_origin") or "unknown")
    _add_into(_ensure_bucket(ledger["by_lens_origin"], origin), row)


def _cache_path(root: Path, run_id: str) -> Path:
    safe = "".join(char if char.isalnum() or char in "._-" else "_" for char in run_id)
    return root / CACHE_DIRNAME / f"{safe}.json"


def _load_cache(path: Path, *, run_id: str, seal_sha256: str) -> list[dict[str, Any]] | None:
    payload = _read_json(path)
    if not isinstance(payload, Mapping):
        return None
    if payload.get("schema_version") != CACHE_SCHEMA:
        return None
    if payload.get("run_id") != run_id or payload.get("seal_sha256") != seal_sha256:
        return None
    rows = payload.get("contributions")
    if not isinstance(rows, list):
        return None
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def _store_cache(
    path: Path,
    *,
    run_id: str,
    seal_sha256: str,
    contributions: list[dict[str, Any]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "schema_version": CACHE_SCHEMA,
        "run_id": run_id,
        "seal_sha256": seal_sha256,
        "contributions": contributions,
    }
    try:
        atomic_write(path, canonical_json(body) + b"\n")
    except OSError:
        return


def _run_contributions(catalog: Any, run_id: str) -> list[dict[str, Any]]:
    archive = catalog.archive(run_id)
    if not archive.sealed:
        return []
    seal = _as_mapping(_read_json(archive.seal_path))
    if seal is None:
        return []
    seal_sha256 = seal.get("seal_sha256")
    sealed_at = seal.get("sealed_at") if isinstance(seal.get("sealed_at"), str) else None
    cache_file = _cache_path(catalog.root, run_id)
    if isinstance(seal_sha256, str) and seal_sha256:
        cached = _load_cache(cache_file, run_id=run_id, seal_sha256=seal_sha256)
        if cached is not None:
            return cached
    roster = _as_mapping(_read_json(archive.path / "roster.v1.json"))
    if roster is None:
        return []
    result = _as_mapping(_read_json(archive.path / "final" / "controller-result.v1.json"))
    record = _as_mapping(_read_json(archive.path / "final" / "research-record.v1.json"))
    receipt = _as_mapping(_read_json(archive.path / "final" / "run-receipt.v1.json"))
    rows = contribution_from_artifacts(
        roster=roster,
        result=result,
        record=record,
        receipt=receipt,
        sealed_at=sealed_at,
    )
    if isinstance(seal_sha256, str) and seal_sha256:
        _store_cache(
            cache_file,
            run_id=run_id,
            seal_sha256=seal_sha256,
            contributions=rows,
        )
    return rows


def aggregate_visible_ledgers(
    catalog: Any,
    *,
    owner_id: str | None,
    client_id: str | None,
) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        runs = catalog.list_visible_runs(owner_id=owner_id, client_id=client_id)
    except Exception:
        return index
    for record in runs:
        run_id = getattr(record, "run_id", None)
        if not isinstance(run_id, str) or not run_id:
            continue
        try:
            for row in _run_contributions(catalog, run_id):
                _apply_contribution(index, row)
        except (OSError, TypeError, ValueError, KeyError):
            continue
    return index


class UsageLedgerComputer:
    """One scan of visible sealed runs, reused across get/list/resolve."""

    def __init__(self, catalog: Any, owner_id: str | None, client_id: str | None) -> None:
        self.catalog = catalog
        self.owner_id = owner_id
        self.client_id = client_id
        self._index: dict[tuple[str, str], dict[str, Any]] | None = None

    def index(self) -> dict[tuple[str, str], dict[str, Any]]:
        if self._index is None:
            self._index = aggregate_visible_ledgers(
                self.catalog,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
        return self._index

    def ledger(self, profile_id: str, version: str) -> dict[str, Any]:
        found = self.index().get((profile_id, version))
        return dict(found) if found is not None else empty_ledger()

    def summary(self, profile_id: str, version: str) -> dict[str, Any]:
        return summarize(self.ledger(profile_id, version))

    def selection_summary_for(self, profile_id: str, version: str) -> dict[str, Any]:
        return selection_summary(self.ledger(profile_id, version))


def attach_list_summaries(
    profiles: list[dict[str, Any]],
    computer: UsageLedgerComputer,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in profiles:
        row = dict(item)
        profile_id = row.get("profile_id")
        version = row.get("version")
        if isinstance(profile_id, str) and isinstance(version, str):
            row["usage_ledger_summary"] = computer.summary(profile_id, version)
        else:
            row["usage_ledger_summary"] = empty_summary()
        rows.append(row)
    return rows


UsageLookup = Callable[[str, str], Mapping[str, Any]]
