"""Optional post-merge adversarial verification wave (#114).

Sampling is sealed and bounded: unique propositions, then batches of claims
per verifier attempt. Verdicts never come from origin class. The frozen
shared-research-contract schema is not extended.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .models import IntakeError
from .proposition_identity import proposition_id_for_key, proposition_key
from .source_origin import VERIFICATION_CLASSES, claim_verification_class

MODE_OFF = "off"
MODE_ADVERSARIAL = "adversarial"
VERIFICATION_MODES = (MODE_OFF, MODE_ADVERSARIAL)
VERDICTS = ("confirmed", "refuted", "unverifiable")
SAMPLE_ALGORITHM = "stable-prefix-by-proposition.v1"
VERIFICATION_BRANCH_PREFIX = "branch:verification:"

_PROFILE_KEYS = ("profile_id", "profile_version", "profile_content_sha256")
_SAMPLE_KEYS = ("max_claims",)
_BUDGET_KEYS = ("max_attempts", "max_claims_per_attempt")
_ALLOWED = frozenset({"mode", "sample", "budget", *_PROFILE_KEYS})
_SHA256 = 64


def verification_branch_id(branch_id: str | None) -> bool:
    return str(branch_id or "").startswith(VERIFICATION_BRANCH_PREFIX)


def normalize_verification(value: Any) -> dict[str, Any] | None:
    """Validate the optional request block. Omitted/null means off."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("verification must be an object")
    unknown = set(value) - _ALLOWED
    if unknown:
        raise IntakeError(
            f"verification contains unsupported fields: {sorted(unknown)}"
        )
    mode = value.get("mode")
    if not isinstance(mode, str) or not mode.strip():
        raise IntakeError("verification.mode must be a non-empty string")
    parsed_mode = mode.strip().casefold()
    if parsed_mode not in VERIFICATION_MODES:
        raise IntakeError(
            f"verification.mode must be one of {list(VERIFICATION_MODES)}"
        )
    if parsed_mode == MODE_OFF:
        extra = set(value) - {"mode"}
        if extra:
            raise IntakeError(
                "verification mode 'off' cannot declare "
                f"{sorted(extra)}"
            )
        return {"mode": MODE_OFF}
    sample = _positive_object(value.get("sample"), "verification.sample", _SAMPLE_KEYS)
    budget = _positive_object(value.get("budget"), "verification.budget", _BUDGET_KEYS)
    pin = {}
    for key in _PROFILE_KEYS:
        raw = value.get(key)
        if not isinstance(raw, str) or not raw.strip():
            raise IntakeError(f"verification.{key} must be a non-empty string")
        pin[key] = raw.strip()
    digest = pin["profile_content_sha256"]
    if len(digest) != _SHA256 or any(ch not in "0123456789abcdef" for ch in digest):
        raise IntakeError(
            "verification.profile_content_sha256 must be a SHA-256 hex digest"
        )
    return {
        "mode": MODE_ADVERSARIAL,
        "sample": sample,
        "budget": budget,
        **pin,
    }


def effective_verification(value: Any) -> dict[str, Any]:
    try:
        parsed = normalize_verification(value)
    except IntakeError:
        parsed = None
    if parsed is None:
        return {"mode": MODE_OFF}
    return parsed


def verification_enabled(block: Any) -> bool:
    return effective_verification(block).get("mode") == MODE_ADVERSARIAL


def request_verification_enabled(request: Mapping[str, Any] | None) -> bool:
    if not isinstance(request, Mapping):
        return False
    return verification_enabled(request.get("verification"))


def _positive_object(
    value: Any, label: str, keys: Sequence[str]
) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise IntakeError(f"{label} must be an object")
    unknown = set(value) - set(keys)
    if unknown:
        raise IntakeError(f"{label} contains unsupported fields: {sorted(unknown)}")
    normalized: dict[str, int] = {}
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            raise IntakeError(f"{label}.{key} must be an integer >= 1")
        normalized[key] = raw
    return normalized


def _evidence_by_claim(
    evidence: Sequence[Mapping[str, Any]],
) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in evidence:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "")
        if claim_id:
            grouped.setdefault(claim_id, []).append(row)
    return grouped


def _packet_quote(packet: Mapping[str, Any]) -> str | None:
    for key in ("quote", "exact_quote"):
        raw = packet.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    citation = packet.get("citation")
    if isinstance(citation, Mapping):
        raw = citation.get("quote")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _bound_quote(
    claim: Mapping[str, Any], bound: Sequence[Mapping[str, Any]]
) -> str | None:
    raw = claim.get("quote")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    for packet in bound:
        quote = _packet_quote(packet)
        if quote:
            return quote
    return None


def _bound_source_ids(
    claim: Mapping[str, Any], bound: Sequence[Mapping[str, Any]]
) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    claim_source = claim.get("source_id")
    if isinstance(claim_source, str) and claim_source.strip():
        ids.append(claim_source.strip())
        seen.add(claim_source.strip())
    for packet in bound:
        source_id = packet.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            continue
        token = source_id.strip()
        if token not in seen:
            seen.add(token)
            ids.append(token)
    return ids


def _class_for_claim(
    claim_id: str,
    claim: Mapping[str, Any],
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] = (),
) -> str | None:
    stamped = claim.get("verification_class")
    if stamped in VERIFICATION_CLASSES:
        return str(stamped)
    if not sources:
        return None
    return claim_verification_class(claim_id, evidence=evidence, sources=sources)


def representative_rows(
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]] = (),
    *,
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """One row per unique proposition, representative = min(claim_id)."""

    packets = _evidence_by_claim(evidence)
    grouped: dict[str, dict[str, Any]] = {}
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        claim_id = str(claim.get("claim_id") or "")
        if not claim_id:
            continue
        bound = packets.get(claim_id, [])
        proposition_id = str(claim.get("proposition_id") or "")
        if not proposition_id:
            proposition_id = proposition_id_for_key(proposition_key(claim, bound))
        row = grouped.get(proposition_id)
        if row is None or claim_id < str(row["claim_id"]):
            grouped[proposition_id] = {
                "claim_id": claim_id,
                "proposition_id": proposition_id,
                "text": claim.get("text"),
                "quote": _bound_quote(claim, bound),
                "source_id": (_bound_source_ids(claim, bound) or [None])[0],
                "source_ids": _bound_source_ids(claim, bound),
                "verification_class": _class_for_claim(
                    claim_id, claim, evidence=evidence, sources=sources
                ),
            }
    return sorted(
        grouped.values(),
        key=lambda item: (str(item["proposition_id"]), str(item["claim_id"])),
    )


def sample_propositions(
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]] = (),
    *,
    max_claims: int,
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] = (),
) -> dict[str, Any]:
    universe = representative_rows(claims, evidence, sources=sources)
    selected = universe[: max(0, int(max_claims))]
    unsampled = universe[len(selected) :]
    return {
        "algorithm": SAMPLE_ALGORITHM,
        "max_claims": int(max_claims),
        "universe_size": len(universe),
        "selected": selected,
        "unsampled": unsampled,
        "selected_claim_ids": [row["claim_id"] for row in selected],
        "selected_proposition_ids": [row["proposition_id"] for row in selected],
        "unsampled_claim_ids": [row["claim_id"] for row in unsampled],
    }


def chunk_batches(
    selected: Sequence[Mapping[str, Any]],
    *,
    max_claims_per_attempt: int,
    max_attempts: int,
) -> dict[str, Any]:
    per = max(1, int(max_claims_per_attempt))
    cap = max(1, int(max_attempts))
    rows = list(selected)
    batches: list[list[dict[str, Any]]] = []
    index = 0
    while index < len(rows) and len(batches) < cap:
        batches.append([dict(row) for row in rows[index : index + per]])
        index += per
    leftover = [dict(row) for row in rows[index:]]
    return {
        "batches": batches,
        "over_budget": leftover,
        "over_budget_claim_ids": [row["claim_id"] for row in leftover],
    }


def pack_batch_objective(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "Adversarial verification of retained claims.",
        "Try to refute each claim with sources (WebFetch, XSearch, paper search).",
        "Output verification_results with verdict confirmed|refuted|unverifiable, "
        "a one-line reason, and source_ids.",
        "Do not emit new synthesis claims.",
    ]
    for row in rows:
        lines.append(f"CLAIM {row.get('claim_id') or ''}")
        lines.append(f"TEXT {row.get('text') or ''}")
        quote = row.get("quote")
        if quote:
            lines.append(f"QUOTE {quote}")
        source_ids = [
            str(item)
            for item in (row.get("source_ids") or ([row.get("source_id")] if row.get("source_id") else []))
            if item
        ]
        if source_ids:
            lines.append("SOURCE_IDS " + " ".join(source_ids))
    return "\n".join(lines)


def _class_of(row: Mapping[str, Any]) -> str | None:
    klass = row.get("verification_class")
    if klass in VERIFICATION_CLASSES:
        return str(klass)
    return None


def attach_verification_classes(
    verdicts: Sequence[Mapping[str, Any]],
    *,
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Stamp source_origin class onto verdict rows. Never changes verdict."""

    attached: list[dict[str, Any]] = []
    for row in verdicts:
        item = dict(row)
        claim_id = str(item.get("claim_id") or "")
        item["verification_class"] = (
            claim_verification_class(claim_id, evidence=evidence, sources=sources)
            if claim_id
            else None
        )
        attached.append(item)
    return attached


def map_verdicts(
    sampled: Sequence[Mapping[str, Any]],
    *,
    results_by_claim: Mapping[str, Mapping[str, Any]] | None = None,
    failed_claim_ids: Sequence[str] = (),
    failed_reason: str = "verifier_attempt_failed",
    known_source_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Host mapping. confirmed/refuted require cited sources; else unverifiable."""

    found = results_by_claim or {}
    failed = {str(item) for item in failed_claim_ids}
    known = None if known_source_ids is None else {str(item) for item in known_source_ids}
    mapped: list[dict[str, Any]] = []
    for row in sampled:
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            continue
        klass = _class_of(row)
        if claim_id in failed:
            mapped.append(
                {
                    "claim_id": claim_id,
                    "verdict": "unverifiable",
                    "reason": failed_reason,
                    "source_ids": [],
                    "verification_class": klass,
                }
            )
            continue
        raw = found.get(claim_id)
        verdict = None
        reason = "verifier_omitted_verdict"
        source_ids: list[str] = []
        if isinstance(raw, Mapping):
            candidate = raw.get("verdict")
            if candidate in VERDICTS:
                verdict = candidate
            reason_raw = raw.get("reason")
            if isinstance(reason_raw, str) and reason_raw.strip():
                reason = reason_raw.strip()
            ids = raw.get("source_ids") or []
            if isinstance(ids, list):
                source_ids = [str(item) for item in ids if str(item)]
        if verdict is None:
            verdict = "unverifiable"
            if not isinstance(raw, Mapping):
                reason = "verifier_omitted_verdict"
            elif raw.get("verdict") not in VERDICTS:
                reason = "verifier_invalid_verdict"
        elif verdict in {"confirmed", "refuted"}:
            if not source_ids:
                verdict = "unverifiable"
                reason = "verifier_missing_evidence"
            elif known is not None and not any(item in known for item in source_ids):
                verdict = "unverifiable"
                reason = "verifier_missing_provenance"
            elif reason in {
                "verifier_omitted_verdict",
                "verifier_invalid_verdict",
                "verifier_missing_evidence",
                "verifier_missing_provenance",
            } or not str(reason).strip():
                verdict = "unverifiable"
                reason = "verifier_missing_reason"
        mapped.append(
            {
                "claim_id": claim_id,
                "verdict": verdict,
                "reason": reason,
                "source_ids": source_ids,
                "verification_class": klass,
            }
        )
    return mapped


def survival_block(
    verdicts: Sequence[Mapping[str, Any]],
    *,
    retained: int,
    unsampled: int | None = None,
) -> dict[str, Any]:
    """Survival among sampled verdicts. Unsamped is coverage, not refuted."""

    rows = list(verdicts)
    confirmed = sum(1 for row in rows if row.get("verdict") == "confirmed")
    refuted = sum(1 for row in rows if row.get("verdict") == "refuted")
    unverifiable = sum(1 for row in rows if row.get("verdict") == "unverifiable")
    sampled = len(rows)
    retained_n = max(0, int(retained))
    if unsampled is None:
        unsampled_n = max(0, retained_n - sampled)
    else:
        unsampled_n = max(0, int(unsampled))
    by_class: dict[str, Any] = {}
    for klass in VERIFICATION_CLASSES:
        class_rows = [
            row
            for row in rows
            if row.get("verification_class") == klass
        ]
        if not class_rows:
            by_class[klass] = {
                "sampled": 0,
                "confirmed": 0,
                "refuted": 0,
                "unverifiable": 0,
                "rate": "not_measured",
            }
            continue
        class_confirmed = sum(
            1 for row in class_rows if row.get("verdict") == "confirmed"
        )
        by_class[klass] = {
            "sampled": len(class_rows),
            "confirmed": class_confirmed,
            "refuted": sum(1 for row in class_rows if row.get("verdict") == "refuted"),
            "unverifiable": sum(
                1 for row in class_rows if row.get("verdict") == "unverifiable"
            ),
            "rate": class_confirmed / len(class_rows),
        }
    return {
        "confirmed": confirmed,
        "refuted": refuted,
        "unverifiable": unverifiable,
        "sampled": sampled,
        "unsampled": unsampled_n,
        "retained": retained_n,
        "rate": (confirmed / sampled) if sampled else None,
        "retained_rate": (confirmed / retained_n) if retained_n else None,
        "coverage": (sampled / retained_n) if retained_n else None,
        "by_verification_class": by_class,
    }


def verdict_notes(verdicts: Sequence[Mapping[str, Any]]) -> list[str]:
    notes: list[str] = []
    for row in verdicts:
        claim_id = row.get("claim_id")
        verdict = row.get("verdict")
        reason = str(row.get("reason") or "").replace("\n", " ").strip()
        if not claim_id or verdict not in VERDICTS:
            continue
        notes.append(f"adversarial_verdict {claim_id}: {verdict} — {reason}")
    return notes


def results_by_claim_from_output(output: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    mapped: dict[str, dict[str, Any]] = {}
    if not isinstance(output, Mapping):
        return mapped
    rows = output.get("verification_results") or []
    if not isinstance(rows, list):
        return mapped
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "")
        if claim_id and claim_id not in mapped:
            mapped[claim_id] = dict(row)
    return mapped
