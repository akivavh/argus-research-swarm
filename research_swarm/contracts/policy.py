"""Fail-closed policy for dynamic research inputs and evidence promotion.

The provider may propose topology and evidence.  It never owns either policy:
the host validates every proposal here before it can affect routing or the
frozen SharedResearchContract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit
import re


CAPABILITIES = frozenset(
    {
        "DISCOVERY",
        "SOURCE_TRACE",
        "PRIMARY_DOC_ANALYSIS",
        "SCIENTIFIC_METHOD",
        "QUANTITATIVE_ANALYSIS",
        "DOMAIN_ADJUDICATION",
        "ADVERSARIAL_CHECK",
    }
)
MODES = frozenset({"AUTO", "SINGLE", "BATCH", "BATCHES", "PANEL", "TEAM"})
SOCIAL_HOSTS = frozenset(
    {
        "bsky.app",
        "facebook.com",
        "instagram.com",
        "linkedin.com",
        "mastodon.social",
        "reddit.com",
        "tiktok.com",
        "twitter.com",
        "x.com",
        "youtube.com",
    }
)

# These values would let a caller smuggle the answer, the expected topology or
# evaluator-only knowledge into what must remain a free-form intake.
# Canonical anti-prefill vocabulary shared by every intake boundary.  Keep
# aliases singular/plural here rather than letting a lower-level caller use a
# weaker subset than the public ResearchRequest parser.
PREFILLED_FIELDS = frozenset(
    {
        "work_unit",
        "work_units",
        "lane",
        "lanes",
        "branch",
        "branches",
        "route",
        "router_decision",
        "route_expected",
        "expected_route",
        "source_packet",
        "source_packets",
        "primary_url",
        "primary_urls",
        "primary_source",
        "primary_sources",
        "source_id",
        "source_ids",
        "evidence",
        "evidence_packet",
        "evidence_packets",
        "semantic",
        "semantics",
        "adjudication",
        "followup",
        "followups",
        "follow_ups",
        "gold",
        "gold_fact",
        "gold_facts",
        "gold_answer",
        "expected_answer",
        "recommendation",
        "final_recommendation",
        "decision",
        "ledger",
        "evidence_ledger",
    }
)


class PolicyViolation(ValueError):
    """A stable, machine-readable policy failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _normalise_key(value: object) -> str:
    return str(value).strip().casefold().replace("-", "_").replace(" ", "_")


def reject_prefilled_fields(payload: Mapping[str, Any]) -> None:
    """Reject evaluator answers or controller internals anywhere in intake."""

    def walk(value: Any, path: str) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                normalised = _normalise_key(key)
                if normalised in PREFILLED_FIELDS:
                    raise PolicyViolation(
                        "PREFILLED_RESEARCH_INPUT",
                        f"{path}.{key} is controlled by the research runtime",
                    )
                walk(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    walk(payload, "$")


OWNER_CONTEXT_PROVENANCE = frozenset(
    {"owner_stated", "inferred_by_client", "derived_from_session"}
)

# Free text cannot carry provenance, so a sentence claiming it is always false
# by construction: nothing downstream can check it and nothing upstream signed
# it. The 2026-08-14 finance run shipped "SANITIZED OWNER FIT
# (OWNER_CONTEXT_PROVIDED, NOT EXTERNAL PROOF)" inside `question`, which is how
# an invented profile ended up steering fifteen lanes. Narrow on purpose: it
# refuses the provenance claim, not the act of describing the owner.
_OWNER_PROVENANCE_CLAIM = re.compile(
    r"owner[\s_-]*context[\s_-]*provided"
    r"|owner[\s_-]*provided"
    r"|owner[\s_-]*stated"
    r"|provided[\s_-]+by[\s_-]+(?:the[\s_-]+)?owner",
    re.IGNORECASE,
)

_FREE_TEXT_INTAKE_FIELDS = ("question", "deliverable", "constraints", "social_scope")


def reject_untyped_owner_provenance(payload: Mapping[str, Any]) -> None:
    """Refuse free text that declares itself to be the owner's own words."""

    for field in _FREE_TEXT_INTAKE_FIELDS:
        value = payload.get(field)
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, str):
                continue
            match = _OWNER_PROVENANCE_CLAIM.search(item)
            if match is None:
                continue
            raise PolicyViolation(
                "UNTYPED_OWNER_PROVENANCE",
                f"{field} claims owner provenance ({match.group(0)!r}); put owner "
                "context in the typed owner_context field, where each line names "
                "who asserted it",
            )


def validate_owner_context(payload: Mapping[str, Any]) -> None:
    """Force every owner-context line to name who asserted it.

    A client may legitimately infer who the research is for. What it may not do
    is present that inference as the owner's own words, because everything
    downstream -- panel selection, lane prompts, the usefulness comparison --
    treats owner context as given rather than as a guess to be checked.

    Requiring the tag is the whole control: a guess stays usable, and stays
    visibly a guess, in the run record and years later in the archive.
    """

    rows = payload.get("owner_context")
    if rows is None:
        return
    if not isinstance(rows, list):
        raise PolicyViolation("INVALID_OWNER_CONTEXT", "owner_context must be an array")
    for index, row in enumerate(rows):
        label = f"owner_context[{index}]"
        if not isinstance(row, Mapping) or not set(row) <= {
            "statement",
            "provenance",
            "source_ref",
        }:
            raise PolicyViolation("INVALID_OWNER_CONTEXT", f"{label} has an invalid shape")
        statement = row.get("statement")
        if not isinstance(statement, str) or not statement.strip():
            raise PolicyViolation(
                "INVALID_OWNER_CONTEXT", f"{label}.statement must be non-empty"
            )
        provenance = row.get("provenance")
        if provenance not in OWNER_CONTEXT_PROVENANCE:
            raise PolicyViolation(
                "INVALID_OWNER_CONTEXT",
                f"{label}.provenance must name who asserted it: "
                f"{sorted(OWNER_CONTEXT_PROVENANCE)}",
            )
        source_ref = row.get("source_ref")
        if provenance == "derived_from_session" and (
            not isinstance(source_ref, str) or not source_ref.strip()
        ):
            raise PolicyViolation(
                "INVALID_OWNER_CONTEXT",
                f"{label} claims a session origin and must name it in source_ref",
            )


def validate_request_mapping(payload: Mapping[str, Any]) -> None:
    reject_prefilled_fields(payload)
    reject_untyped_owner_provenance(payload)
    validate_owner_context(payload)
    question = payload.get("question")
    deliverable = payload.get("deliverable")
    if not isinstance(question, str) or not question.strip():
        raise PolicyViolation("INVALID_RESEARCH_REQUEST", "question must be non-empty")
    if not isinstance(deliverable, str) or not deliverable.strip():
        raise PolicyViolation("INVALID_RESEARCH_REQUEST", "deliverable must be non-empty")
    mode = str(payload.get("mode", "AUTO")).upper()
    if mode not in MODES:
        raise PolicyViolation("INVALID_RESEARCH_MODE", f"unsupported mode {mode!r}")
    visibility = str(payload.get("visibility", "shared")).casefold()
    if visibility not in {"shared", "private"}:
        raise PolicyViolation(
            "INVALID_RESEARCH_VISIBILITY", "visibility must be shared or private"
        )
    local_sources = payload.get("local_sources", [])
    if not isinstance(local_sources, list) or any(
        not isinstance(path, str) or not path.strip() for path in local_sources
    ):
        raise PolicyViolation(
            "INVALID_RESEARCH_REQUEST", "local_sources must be an array of file paths"
        )


def canonical_url(value: str) -> str:
    """Canonical URL identity used for dedupe, not for fetching."""

    try:
        parsed = urlsplit(value.strip())
    except ValueError as exc:
        raise PolicyViolation("INVALID_SOURCE_URL", str(exc)) from exc
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        raise PolicyViolation("INVALID_SOURCE_URL", "only absolute HTTP(S) URLs are allowed")
    host = parsed.hostname.casefold()
    port = parsed.port
    netloc = host if port is None else f"{host}:{port}"
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit((parsed.scheme.casefold(), netloc, path, parsed.query, ""))


def is_social_url(value: str | None) -> bool:
    if not value:
        return False
    try:
        host = (urlsplit(value).hostname or "").casefold()
    except ValueError:
        return False
    return any(host == candidate or host.endswith(f".{candidate}") for candidate in SOCIAL_HOSTS)


def publisher_domain(value: str | None) -> str | None:
    """Group a URL by the party that publishes it.

    ``docs.example.com`` and ``example.com`` are the same publisher, so a run
    that only ever opened those two has consulted one party, not two.  This is
    the last two labels rather than the public suffix list: a multi-label
    suffix such as ``co.uk`` collapses to ``co.uk`` and over-groups.  That is
    acceptable because the only consumer challenges thin searches and never
    blocks one.
    """

    if not value:
        return None
    try:
        host = (urlsplit(value).hostname or "").casefold()
    except ValueError:
        return None
    if not host:
        return None
    labels = [label for label in host.split(".") if label]
    if len(labels) < 2:
        return host
    return ".".join(labels[-2:])


ABSENCE_RELATIONS = frozenset({"not_observed", "insufficient"})


def bounded_absence_claims(
    *,
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project every "the source does not say it" finding with its exact bound.

    The ledger states absences honestly: each one names the documents actually
    opened.  Free prose summarising the same run does not inherit that bound,
    and prose is what a reader sees.  Run ``rs_01M0AWV68EYYRBEPTQQ51T0T0Z``
    recorded "documentation *retrieved for this run* does not say ..." and its
    summary reported "a documentation gap" -- true and false respectively.

    Surfacing this projection next to the summary is the whole point: an
    absence arrives with the list of what was read, so nobody has to trust the
    paragraph.  It reads the ledger and never edits it.
    """

    source_by_id = {str(row.get("source_id")): row for row in sources}
    claim_by_id = {str(row.get("claim_id")): row for row in claims}
    grouped: dict[str, dict[str, Any]] = {}
    for packet in evidence:
        if str(packet.get("evidence_relation")) not in ABSENCE_RELATIONS:
            continue
        claim_id = str(packet.get("claim_id"))
        claim = claim_by_id.get(claim_id)
        if claim is None:
            continue
        row = grouped.setdefault(
            claim_id,
            {
                "claim_id": claim_id,
                "claim_text": claim.get("text"),
                "dispositions": set(),
                "checked_sources": [],
            },
        )
        row["dispositions"].add(str(packet.get("disposition")))
        source = source_by_id.get(str(packet.get("source_id")))
        if source is None:
            continue
        entry = {
            "source_id": source.get("source_id"),
            "url": source.get("url"),
            "access_state": source.get("access_state"),
        }
        if entry not in row["checked_sources"]:
            row["checked_sources"].append(entry)

    return [
        {
            "claim_id": row["claim_id"],
            "claim_text": row["claim_text"],
            "dispositions": sorted(row["dispositions"]),
            "checked_sources": row["checked_sources"],
            "bound": (
                "This absence is bounded to the "
                f"{len(row['checked_sources'])} source(s) listed here and says "
                "nothing about material nobody opened."
            ),
        }
        for row in grouped.values()
    ]


def unresolved_claim_search_breadth(
    *,
    claims: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Challenge unresolved claims settled against a single publisher.

    A claim that stays ``unknown`` or ``followup_required`` is the runtime
    saying "the world did not answer this".  That reading is only earned once
    more than one party has actually been read: social sources cannot settle a
    world claim by contract, and one publisher's own pages cannot prove what
    that publisher never documented anywhere else.

    Observed live on 2026-08-18 in run ``rs_01M0AWV68EYYRBEPTQQ51T0T0Z``: the
    runtime declared an xAI documentation gap after retrieving five pages, all
    under ``x.ai``, while the answer sat in xAI's public repository on another
    domain.  This never blocks -- it names the thin search so the reader can
    tell "nobody documented it" apart from "we only asked one party".
    """

    # Scope lives on the evidence, not the claim: one claim can hold an adopted
    # "the post says X" packet next to an open "and it is true" packet. Only
    # the second kind is measured here.
    domains_by_claim: dict[str, set[str]] = {}
    world_dispositions: dict[str, set[str]] = {}
    source_by_id = {str(row.get("source_id")): row for row in sources}
    for packet in evidence:
        if packet.get("scope") != "about_the_world":
            continue
        claim_id = str(packet.get("claim_id"))
        world_dispositions.setdefault(claim_id, set()).add(
            str(packet.get("disposition"))
        )
        domains_by_claim.setdefault(claim_id, set())
        source = source_by_id.get(str(packet.get("source_id")))
        if source is None or source.get("access_state") != "retrieved":
            continue
        url = source.get("url")
        if is_social_url(url):
            continue
        domain = publisher_domain(url)
        if domain:
            domains_by_claim[claim_id].add(domain)

    challenges: list[dict[str, Any]] = []
    for claim in claims:
        claim_id = str(claim.get("claim_id"))
        dispositions = world_dispositions.get(claim_id)
        if not dispositions or dispositions - {"unknown", "followup_required"}:
            continue
        domains = sorted(domains_by_claim.get(claim_id, set()))
        if len(domains) > 1:
            continue
        challenges.append(
            {
                "claim_id": claim_id,
                "authority_domains": domains,
                "reason": (
                    "This claim about the world stayed unresolved after reading "
                    f"{len(domains)} publisher domain(s): {domains or ['none']}. "
                    "An unresolved claim is not evidence that the answer does "
                    "not exist; it is evidence that few parties were asked."
                ),
            }
        )
    return challenges


def validate_branch_proposal(branch: Mapping[str, Any]) -> None:
    capability = str(branch.get("capability", "")).upper()
    if capability not in CAPABILITIES:
        raise PolicyViolation(
            "UNKNOWN_BRANCH_CAPABILITY", f"unsupported capability {capability!r}"
        )
    if not str(branch.get("objective", "")).strip():
        raise PolicyViolation("INVALID_BRANCH_PROPOSAL", "objective must be non-empty")
    if not str(branch.get("rationale", "")).strip():
        raise PolicyViolation(
            "INVALID_BRANCH_PROPOSAL", "material expansion needs a structured rationale"
        )


def source_may_support_world_claim(source: Mapping[str, Any]) -> bool:
    """Only retained primary material scoped to the world can be decisive.

    Hostname classification is defense in depth, not the semantic boundary:
    material about a post or about what another source says cannot establish a
    world proposition even when a worker mislabels its authority as primary.
    """

    return bool(
        source.get("kind") in {"material", "corroborating", "contradictory"}
        and source.get("access_state") == "retrieved"
        and source.get("authority") in {"primary_publisher", "primary_repository"}
        and source.get("scope") == "about_the_world"
        and source.get("artifact_ref")
        and source.get("origin_bytes_verified") is True
        and not is_social_url(source.get("url"))
    )


def citation_is_exact(citation: Mapping[str, Any] | None, retained_text: str) -> bool:
    if not citation:
        return False
    quote = citation.get("quote")
    if not isinstance(quote, str) or not quote:
        return False
    locator = citation.get("locator")
    selected = retained_text
    if isinstance(locator, Mapping):
        start = locator.get("line_start")
        end = locator.get("line_end")
        if isinstance(start, int) and isinstance(end, int):
            lines = retained_text.splitlines()
            if start < 1 or end < start or end > len(lines):
                return False
            selected = "\n".join(lines[start - 1 : end])
    return quote in selected


def disposition_for(
    relation: str,
    *,
    source: Mapping[str, Any],
    citation_exact: bool,
    actionable_gap: bool = False,
) -> str:
    relation = relation.casefold()
    decisive = source_may_support_world_claim(source) and citation_exact
    if relation == "supports" and decisive:
        return "adopt"
    if relation == "contradicts" and decisive:
        return "reject"
    if actionable_gap:
        return "followup_required"
    return "unknown"
