"""Conservative proposition identity ``exact-text-scope.v1``.

Two observations are the same proposition only when normalised text and
compatible scope both match exactly. Attempt-scoped claim ids stay intact;
this module only assigns a shared ``proposition_id`` and links opposing
evidence on that identity.

No embeddings and no provider call. In doubt, two propositions.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from .prefixed_ids import safe_id

NORMALIZATION_ID = "exact-text-scope.v1"
ABSENT = "<absent>"
DECISIVE_ADOPT = "adopt"
DECISIVE_REJECT = "reject"
_WHITESPACE = re.compile(r"\s+", re.UNICODE)

PropositionKey = tuple[str, tuple[str, str, tuple[str, ...]], str]


def normalize_claim_text(text: Any) -> str:
    """Case-folded NFKC text with whitespace runs collapsed. Nothing else."""

    if not isinstance(text, str):
        return ""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _WHITESPACE.sub(" ", folded).strip()


def _scope_token(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ABSENT
    return unicodedata.normalize("NFKC", value).casefold().strip()


def scope_key(
    claim: Mapping[str, Any], evidence_rows: Sequence[Mapping[str, Any]]
) -> tuple[str, str, tuple[str, ...]]:
    """Claim type, temporal scope and the evidence scopes bound to the claim."""

    evidence_scopes = sorted({_scope_token(row.get("scope")) for row in evidence_rows})
    return (
        _scope_token(claim.get("claim_type")),
        _scope_token(claim.get("temporal_scope")),
        tuple(evidence_scopes),
    )


def proposition_key(
    claim: Mapping[str, Any], evidence_rows: Sequence[Mapping[str, Any]]
) -> PropositionKey:
    """Conservative proposition identity: exact normalised text plus scope."""

    text = normalize_claim_text(claim.get("text"))
    if text:
        unmergeable = ""
    else:
        unmergeable = str(claim.get("claim_id") or "").strip()
        if not unmergeable:
            # Blank text never merges with another observation. Prefer claim_id;
            # without one, keep the row alone via owner + type rather than id().
            unmergeable = "|".join(
                (
                    str(claim.get("owner_branch_id") or ""),
                    _scope_token(claim.get("claim_type")),
                    "unkeyed-blank",
                )
            )
    return (text, scope_key(claim, evidence_rows), unmergeable)


def proposition_id_for_key(key: PropositionKey) -> str:
    text, scope, unmergeable = key
    payload = json.dumps(
        {
            "normalization": NORMALIZATION_ID,
            "text": text,
            "claim_type": scope[0],
            "temporal_scope": scope[1],
            "evidence_scopes": list(scope[2]),
            "unmergeable": unmergeable,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return safe_id("proposition", digest)


def observation_disposition(
    claim_id: str,
    *,
    epistemic: Mapping[str, Any],
    ledger_revisions: Sequence[Mapping[str, Any]],
    evidence_rows: Sequence[Mapping[str, Any]],
) -> str:
    """Claim-level disposition: epistemic, then ledger, then packets."""

    recorded = epistemic.get(claim_id)
    if isinstance(recorded, str) and recorded.strip():
        return recorded.strip()
    for row in reversed(list(ledger_revisions)):
        if row.get("claim_id") != claim_id:
            continue
        value = row.get("disposition")
        if isinstance(value, str) and value.strip():
            return value.strip()
        break
    decisive = {
        str(row.get("disposition") or "").strip()
        for row in evidence_rows
        if str(row.get("disposition") or "").strip()
    }
    if DECISIVE_ADOPT in decisive and DECISIVE_REJECT in decisive:
        return "unknown"
    for candidate in (DECISIVE_REJECT, DECISIVE_ADOPT, "followup_required"):
        if candidate in decisive:
            return candidate
    return "unknown"


def _evidence_by_claim(evidence: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in evidence:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "")
        if claim_id:
            grouped[claim_id].append(row)
    return grouped


def _claims_and_evidence(
    result: Mapping[str, Any] | Any,
) -> tuple[list[MutableMapping[str, Any]], list[MutableMapping[str, Any]], Sequence[Mapping[str, Any]], Mapping[str, Any]]:
    if isinstance(result, Mapping):
        claims = [row for row in (result.get("claims") or []) if isinstance(row, MutableMapping)]
        evidence = [row for row in (result.get("evidence") or []) if isinstance(row, MutableMapping)]
        ledger = [row for row in (result.get("ledger_revisions") or []) if isinstance(row, Mapping)]
        epistemic = result.get("epistemic")
        epistemic = epistemic if isinstance(epistemic, Mapping) else {}
        return claims, evidence, ledger, epistemic
    claims = list(getattr(result, "claims", []) or [])
    evidence = list(getattr(result, "evidence", []) or [])
    ledger = list(getattr(result, "ledger_revisions", []) or [])
    epistemic = getattr(result, "epistemic", {}) or {}
    if not isinstance(epistemic, Mapping):
        epistemic = {}
    return claims, evidence, ledger, epistemic


def assign_proposition_identities(result: Mapping[str, Any] | Any) -> dict[str, str]:
    """Stamp ``proposition_id`` on each claim row. Observations stay distinct."""

    claims, evidence, _, _ = _claims_and_evidence(result)
    by_claim = _evidence_by_claim(evidence)
    minted: dict[PropositionKey, str] = {}
    assigned: dict[str, str] = {}
    for claim in claims:
        packets = by_claim.get(str(claim.get("claim_id") or ""), [])
        key = proposition_key(claim, packets)
        proposition_id = minted.setdefault(key, proposition_id_for_key(key))
        claim["proposition_id"] = proposition_id
        claim_id = str(claim.get("claim_id") or "")
        if claim_id:
            assigned[claim_id] = proposition_id
    return assigned


def relink_counterevidence_by_proposition(result: Mapping[str, Any] | Any) -> None:
    """Link opposing packets that share a proposition, not only a claim id."""

    claims, evidence, _, _ = _claims_and_evidence(result)
    by_claim = {str(row.get("claim_id") or ""): row for row in claims if row.get("claim_id")}
    opposite = {"supports": "contradicts", "contradicts": "supports"}
    for packet in evidence:
        packet["counterevidence_source_ids"] = []
    for packet in evidence:
        relation = opposite.get(str(packet.get("evidence_relation") or ""))
        if relation is None:
            continue
        source_id = packet.get("source_id")
        if not source_id:
            continue
        claim = by_claim.get(str(packet.get("claim_id") or ""))
        proposition_id = claim.get("proposition_id") if isinstance(claim, Mapping) else None
        claim_id = str(packet.get("claim_id") or "")
        linked: set[str] = set()
        for other in evidence:
            if other is packet:
                continue
            if other.get("evidence_relation") != relation:
                continue
            other_source = other.get("source_id")
            if not other_source:
                continue
            other_claim = by_claim.get(str(other.get("claim_id") or ""))
            other_proposition = (
                other_claim.get("proposition_id") if isinstance(other_claim, Mapping) else None
            )
            same_proposition = bool(
                proposition_id and other_proposition and proposition_id == other_proposition
            )
            same_claim = bool(claim_id) and claim_id == str(other.get("claim_id") or "")
            if same_proposition or same_claim:
                linked.add(str(other_source))
        packet["counterevidence_source_ids"] = sorted(linked)


def apply_proposition_identity(result: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Assign identities, link opposing evidence, and return headline metrics."""

    assign_proposition_identities(result)
    relink_counterevidence_by_proposition(result)
    return summarize_propositions(result)


def summarize_propositions(result: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Headline counts for receipt and record. Conservative exact-text identity."""

    claims, evidence, ledger, epistemic = _claims_and_evidence(result)
    by_claim = _evidence_by_claim(evidence)
    groups: dict[PropositionKey, dict[str, Any]] = {}
    text_only: set[tuple[str, str]] = set()
    dispositions: Counter[str] = Counter()
    observations = 0
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        observations += 1
        claim_id = str(claim.get("claim_id") or "")
        packets = by_claim.get(claim_id, [])
        key = proposition_key(claim, packets)
        disposition = observation_disposition(
            claim_id,
            epistemic=epistemic,
            ledger_revisions=ledger,
            evidence_rows=packets,
        )
        dispositions[disposition] += 1
        group = groups.setdefault(
            key, {"observations": 0, "dispositions": set(), "lenses": set()}
        )
        group["observations"] += 1
        group["dispositions"].add(disposition)
        group["lenses"].add(str(claim.get("owner_branch_id") or ""))
        text_only.add((key[0], key[2]))
    unique = len(groups)
    contested = sum(
        1
        for group in groups.values()
        if DECISIVE_ADOPT in group["dispositions"]
        and DECISIVE_REJECT in group["dispositions"]
    )
    duplicated = sum(1 for group in groups.values() if group["observations"] > 1)
    multi_lens = sum(1 for group in groups.values() if len(group["lenses"]) > 1)
    largest = max((group["observations"] for group in groups.values()), default=0)
    return {
        "normalization": NORMALIZATION_ID,
        "observations": observations,
        "unique_propositions": unique,
        "unique_propositions_text_only": len(text_only),
        "contested_propositions": contested,
        "duplicated_propositions": duplicated,
        "propositions_with_multiple_lenses": multi_lens,
        "max_observations_on_one_proposition": largest,
        "observations_per_proposition": round(observations / unique, 3) if unique else 0.0,
        "dispositions": dict(sorted(dispositions.items())),
    }


def propositions_block(result: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Receipt/record projection: the three headline counts plus the rule id."""

    summary = summarize_propositions(result)
    return {
        "normalization": summary["normalization"],
        "observations": summary["observations"],
        "unique_propositions": summary["unique_propositions"],
        "contested_propositions": summary["contested_propositions"],
    }
