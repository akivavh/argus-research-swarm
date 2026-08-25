"""Offline conversion of the legacy finance panel15 into immutable candidates.

Direct reuse of sealed catalog bytes is authorized for this
catalog.  Source bytes are sealed under ``catalogs/finance-library-panel15-legacy-v1``
with path/hash provenance; the legacy tree is never modified.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Mapping

import yaml

from .archive import canonical_json, sha256_bytes
from .models import (
    specialist_profile_content_sha256,
    validate_specialist_profile_snapshot,
)
from .roster import build_roster, infer_roster_topology

PANEL_ID = "finance-library-panel15-legacy-v1"
PANEL_VERSION = "1"
PROFILE_VERSION = "0.1.0-legacy"
CATALOG_RELATIVE = Path("catalogs") / "finance-library-panel15-legacy-v1"
SOURCE_YAML_NAME = "finance_library_expansion_panel15_grok46_20260814.yaml"
SOURCE_PROMPT_NAME = "finance_library_candidate_agent_v1.md"

EXPECTED_SOURCE_YAML_SHA256 = (
    "aaececa91c1b18f09c5d5b8b8a84fb9eaddca3717463e148ea7fbd72a6972c18"
)
EXPECTED_SOURCE_PROMPT_SHA256 = (
    "6e93292c06c9afba1186c136a7991e7cf25bf1f3ae423cf4b9f2f21fc2a43882"
)

LEGACY_ORIGIN_PATHS = {
    SOURCE_YAML_NAME: (
        "sealed-origin/configs/"
        "finance_library_expansion_panel15_grok46_20260814.yaml"
    ),
    SOURCE_PROMPT_NAME: (
        "sealed-origin/prompts/"
        "finance_library_candidate_agent_v1.md"
    ),
}

FINANCE_PANEL15_PROFILE_IDS: frozenset[str] = frozenset(
    {
        "household_finance_lifecycle_economist",
        "consumer_credit_debt_overindebtedness_scientist",
        "behavioral_finance_self_control_scientist",
        "executive_function_financial_decision_neuropsychologist",
        "financial_wellbeing_therapy_intervention_scientist",
        "germany_eu_consumer_finance_public_policy_specialist",
        "german_tax_pension_social_insurance_scholar",
        "portfolio_asset_allocation_academic",
        "household_risk_insurance_resilience_specialist",
        "housing_mortgage_rent_buy_economist",
        "labor_human_capital_early_career_economist",
        "financial_education_hci_low_friction_researcher",
        "systematic_review_causal_inference_methodologist",
        "multilingual_research_librarian_bibliographer",
        "adversarial_redundancy_pseudoscience_red_team",
    }
)

_CAPABILITY_BY_LANE: dict[str, str] = {
    "household_finance_lifecycle_economist": "DOMAIN_ADJUDICATION",
    "consumer_credit_debt_overindebtedness_scientist": "SCIENTIFIC_METHOD",
    "behavioral_finance_self_control_scientist": "SCIENTIFIC_METHOD",
    "executive_function_financial_decision_neuropsychologist": "SCIENTIFIC_METHOD",
    "financial_wellbeing_therapy_intervention_scientist": "SCIENTIFIC_METHOD",
    "germany_eu_consumer_finance_public_policy_specialist": "PRIMARY_DOC_ANALYSIS",
    "german_tax_pension_social_insurance_scholar": "PRIMARY_DOC_ANALYSIS",
    "portfolio_asset_allocation_academic": "QUANTITATIVE_ANALYSIS",
    "household_risk_insurance_resilience_specialist": "DOMAIN_ADJUDICATION",
    "housing_mortgage_rent_buy_economist": "DOMAIN_ADJUDICATION",
    "labor_human_capital_early_career_economist": "DOMAIN_ADJUDICATION",
    "financial_education_hci_low_friction_researcher": "SCIENTIFIC_METHOD",
    "systematic_review_causal_inference_methodologist": "SCIENTIFIC_METHOD",
    "multilingual_research_librarian_bibliographer": "DISCOVERY",
    "adversarial_redundancy_pseudoscience_red_team": "ADVERSARIAL_CHECK",
}

_PROFILE_TITLE_RE = re.compile(r"^PROFILE:\s*(.+)$", re.MULTILINE)


class LegacyFinanceCatalogError(RuntimeError):
    """Legacy finance catalog bytes or transformation are invalid."""


def default_catalog_root(repo_root: str | Path | None = None) -> Path:
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[1]
    return Path(repo_root).expanduser().resolve() / CATALOG_RELATIVE


def profile_authoring_template() -> dict[str, Any]:
    """Reusable blank method scaffold for client-authored profiles."""

    return {
        "schema_version": "specialist-profile-authoring-template.v1",
        "instructions": [
            "Fill mission, checklist, limits and output_schema for a reusable method.",
            "Register only as CANDIDATE; promotion requires sealed evidence later.",
            "Do not invent Grok topology authority; clients own roster selection.",
            "Preserve provenance path/hash when adapting an existing profile.",
        ],
        "snapshot_scaffold": {
            "schema_version": "specialist-profile-snapshot.v1",
            "profile_id": "<stable-id>",
            "version": "0.1.0",
            "content_sha256": "",
            "qualification_state": "CANDIDATE",
            "domain": "<domain>",
            "capability": "DISCOVERY",
            "mission": "<mission>",
            "verifiable_deliverables": ["<deliverable>"],
            "method_checklist": ["<step>"],
            "source_hierarchy": [
                "Primary official publisher, journal, DOI or issuing-institution page",
                "Systematic review used only to locate primary material",
                "Secondary commentary never sufficient for world claims",
            ],
            "limits": ["Do not fabricate citations or identifiers."],
            "contraindications": [
                "The task requires inventing roster members or altering topology."
            ],
            "stop_rules": [
                "Every material claim is bound to retained evidence or an explicit gap."
            ],
            "required_tools": ["WebSearch", "WebFetch"],
            "required_inputs": [],
            "output_schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["findings", "evidence", "gaps"],
                "properties": {
                    "findings": {"type": "array", "items": {"type": "object"}},
                    "evidence": {"type": "array", "items": {"type": "object"}},
                    "gaps": {"type": "array", "items": {"type": "string"}},
                    "partial_synthesis": {"type": "string"},
                },
            },
            "provenance": {
                "origin": "<authoring-client>",
                "license": "project-internal pending repository license declaration",
                "upstream_commit": None,
                "upstream_path": None,
                "upstream_sha256": None,
            },
            "qualification": {
                "workload_ids": [],
                "run_ids": [],
                "metrics": {},
                "known_failures": [],
                "decision_reason": "Awaiting sealed live qualification.",
                "qualification_binding": None,
                "head_to_head_refs": [],
            },
        },
    }


def _sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _load_sources(catalog_root: Path) -> tuple[bytes, bytes, dict[str, Any]]:
    sources = catalog_root / "sources"
    yaml_path = sources / SOURCE_YAML_NAME
    prompt_path = sources / SOURCE_PROMPT_NAME
    if not yaml_path.is_file() or not prompt_path.is_file():
        raise LegacyFinanceCatalogError(
            "sealed legacy sources missing under catalogs/.../sources"
        )
    yaml_bytes = yaml_path.read_bytes()
    prompt_bytes = prompt_path.read_bytes()
    yaml_digest = sha256_bytes(yaml_bytes)
    prompt_digest = sha256_bytes(prompt_bytes)
    if yaml_digest != EXPECTED_SOURCE_YAML_SHA256:
        raise LegacyFinanceCatalogError(
            f"source YAML sha256 drift: {yaml_digest} != {EXPECTED_SOURCE_YAML_SHA256}"
        )
    if prompt_digest != EXPECTED_SOURCE_PROMPT_SHA256:
        raise LegacyFinanceCatalogError(
            f"source prompt sha256 drift: {prompt_digest} != {EXPECTED_SOURCE_PROMPT_SHA256}"
        )
    try:
        parsed = yaml.safe_load(yaml_bytes.decode("utf-8"))
    except yaml.YAMLError as exc:
        raise LegacyFinanceCatalogError(f"legacy YAML is not parseable: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("lanes"), list):
        raise LegacyFinanceCatalogError("legacy YAML lacks lanes[]")
    if len(parsed["lanes"]) != 15:
        raise LegacyFinanceCatalogError(
            f"expected exactly 15 lanes, found {len(parsed['lanes'])}"
        )
    return yaml_bytes, prompt_bytes, parsed


def _profile_title(focus: str) -> str:
    match = _PROFILE_TITLE_RE.search(focus)
    if match:
        return match.group(1).strip()
    first = focus.strip().splitlines()[0].strip()
    return first or "Untitled specialist"


def _lane_source_unit(lane: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": lane["id"],
        "surface": lane.get("surface", lane["id"]),
        "quota": lane.get("quota"),
        "focus": lane["focus"],
        "queries": list(lane.get("queries") or []),
    }


def _research_output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["findings", "evidence", "claims", "gaps", "partial_synthesis"],
        "properties": {
            "findings": {"type": "array", "items": {"type": "object"}},
            "evidence": {"type": "array", "items": {"type": "object"}},
            "claims": {"type": "array", "items": {"type": "object"}},
            "gaps": {"type": "array", "items": {"type": "string"}},
            "partial_synthesis": {"type": "string"},
        },
        "description": (
            "Research-only worker output. Topology authority fields such as "
            "branch_proposals are intentionally absent."
        ),
    }


def _build_profile(
    lane: Mapping[str, Any],
    *,
    yaml_digest: str,
    prompt_digest: str,
    prompt_revision: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    lane_id = str(lane["id"])
    if lane_id not in _CAPABILITY_BY_LANE:
        raise LegacyFinanceCatalogError(f"missing capability mapping for lane {lane_id}")
    unit = _lane_source_unit(lane)
    unit_digest = sha256_bytes(canonical_json(unit))
    focus = str(lane["focus"])
    title = _profile_title(focus)
    queries = [str(item) for item in lane.get("queries") or []]
    snapshot: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": lane_id,
        "version": PROFILE_VERSION,
        "content_sha256": "",
        "qualification_state": "CANDIDATE",
        "domain": "personal finance evidence library expansion",
        "capability": _CAPABILITY_BY_LANE[lane_id],
        "mission": (
            f"As {title}, answer the complete shared finance-library expansion question; "
            "the professional lens changes scrutiny, not scope."
        ),
        "verifiable_deliverables": [
            "Independently attributable ADD/near-miss/no-add findings with source bindings.",
            "Exact title/authority identity verified through opened primary pages.",
            "Explicit gaps and the strongest case against expanding the corpus.",
        ],
        "method_checklist": [
            "Apply the sealed shared prompt finance_library_candidate_agent_v1.md.",
            "Use the frozen duplicate-exclusion inventory as a hard baseline.",
            "Open sources directly; search snippets are not verification.",
            "Permit zero candidates; do not force a count.",
            "Do not research price, purchase location or download instructions.",
            "Do not invent citations, editions, identifiers or quotes.",
        ],
        "source_hierarchy": [
            "Official publisher, journal, DOI, library-catalog or issuing-institution page",
            "Peer-reviewed study, systematic review, meta-analysis or official report/PDF",
            "Secondary commentary only as a lead, never as world authority",
        ],
        "limits": [
            "Public-source bibliographic and evidence research only.",
            "Tools restricted to WebSearch and WebFetch.",
            "No private data and no owner diagnosis assertions.",
            "No lane integrates other lanes; adjudication remains client/host-side.",
        ],
        "contraindications": [
            "The client asks the worker to add, remove or replace roster members.",
            "The task requires writing files, shell, purchases or external mutation.",
        ],
        "stop_rules": [
            "Every ADD candidate cites verifying source packet identity/authority.",
            "Empty candidates is valid when nothing passes.",
            "Counterevidence and near misses are preserved.",
        ],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": [
            f"shared_prompt_sha256:{prompt_digest}",
            f"prompt_revision:{prompt_revision}",
            f"legacy_lane_source_sha256:{unit_digest}",
        ],
        "output_schema": _research_output_schema(),
        "provenance": {
            "origin": (
                "legacy sealed finance panel15 "
                "(authorized reuse)"
            ),
            "license": "legacy-local-unknown; reuse authorized by owner for this catalog",
            "upstream_commit": None,
            "upstream_path": (
                f"{LEGACY_ORIGIN_PATHS[SOURCE_YAML_NAME]}#lanes/{lane_id}"
            ),
            "upstream_sha256": yaml_digest,
        },
        "qualification": {
            "workload_ids": [
                "finance-library-expansion-panel15-grok46-real-20260814-001"
            ],
            "run_ids": [
                "finance-library-expansion-panel15-grok46-real-20260814-001"
            ],
            "metrics": {
                "historical_evidence_only": True,
                "promotion_status": "CANDIDATE",
            },
            "known_failures": [
                "Historical A0 complete tree was not sealed at run completion; "
                "score only after identical dual inventories."
            ],
            "decision_reason": (
                "Imported from owner-authorized legacy panel bytes as CANDIDATE; "
                "historical evidence is recorded but does not auto-promote."
            ),
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    snapshot["content_sha256"] = specialist_profile_content_sha256(snapshot)
    snapshot = validate_specialist_profile_snapshot(snapshot)
    transformation = {
        "schema_version": "profile-transformation-manifest.v1",
        "profile_id": lane_id,
        "profile_version": PROFILE_VERSION,
        "profile_content_sha256": snapshot["content_sha256"],
        "source_yaml_sha256": yaml_digest,
        "source_prompt_sha256": prompt_digest,
        "legacy_origin_yaml": LEGACY_ORIGIN_PATHS[SOURCE_YAML_NAME],
        "legacy_origin_prompt": LEGACY_ORIGIN_PATHS[SOURCE_PROMPT_NAME],
        "lane_source_unit_sha256": unit_digest,
        "lane_source_unit": unit,
        "transformations": [
            "Parse sealed YAML lanes[] entry by id.",
            "Map lens to Capability enum without inventing new tools.",
            "Bind shared prompt hash into required_inputs.",
            "Force qualification_state=CANDIDATE with historical-evidence metadata.",
            "Use research-only output_schema without branch_proposals.",
        ],
    }
    return snapshot, transformation


def panel_content_sha256(value: Mapping[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("content_sha256", None)
    return sha256_bytes(canonical_json(unsigned))


def build_finance_library_panel15_catalog(
    catalog_root: str | Path | None = None,
) -> dict[str, Any]:
    """Build the immutable candidate catalog from sealed legacy sources."""

    root = Path(catalog_root) if catalog_root is not None else default_catalog_root()
    root = root.expanduser().resolve()
    yaml_bytes, prompt_bytes, parsed = _load_sources(root)
    yaml_digest = sha256_bytes(yaml_bytes)
    prompt_digest = sha256_bytes(prompt_bytes)
    prompt_revision = str(parsed.get("prompt_revision") or "unknown")

    profiles: list[dict[str, Any]] = []
    transformations: list[dict[str, Any]] = []
    panel_members: list[dict[str, Any]] = []
    for lane in parsed["lanes"]:
        if not isinstance(lane, Mapping) or "id" not in lane or "focus" not in lane:
            raise LegacyFinanceCatalogError("lane entry missing id/focus")
        snapshot, transformation = _build_profile(
            lane,
            yaml_digest=yaml_digest,
            prompt_digest=prompt_digest,
            prompt_revision=prompt_revision,
        )
        profiles.append(snapshot)
        transformations.append(transformation)
        panel_members.append(
            {
                "member_id": snapshot["profile_id"],
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "default_focus": str(lane["focus"]),
                "starter_queries": [str(item) for item in lane.get("queries") or []],
            }
        )

    if len({item["profile_id"] for item in profiles}) != 15:
        raise LegacyFinanceCatalogError("profile_id collision in finance panel conversion")

    panel: dict[str, Any] = {
        "schema_version": "panel-template.v1",
        "panel_id": PANEL_ID,
        "version": PANEL_VERSION,
        "content_sha256": "",
        "topology": "PANEL",
        "qualification_state": "CANDIDATE",
        "domain": "personal finance evidence library expansion",
        "members": panel_members,
        "non_substitutability_reason": (
            "Fifteen heterogeneous professional lenses scrutinize the same corpus "
            "and question; no single lens substitutes for the panel's coverage of "
            "household finance, policy, methods, multilingual discovery and adversarial check."
        ),
        "historical_evidence": {
            "baseline_run_id": (
                "finance-library-expansion-panel15-grok46-real-20260814-001"
            ),
            "baseline_config": LEGACY_ORIGIN_PATHS[SOURCE_YAML_NAME],
            "shared_prompt": LEGACY_ORIGIN_PATHS[SOURCE_PROMPT_NAME],
            "lanes_completed": 15,
            "note": (
                "Historical evidence only. A0 tree seal was incomplete at completion; "
                "do not score without identical dual inventories."
            ),
        },
        "shared_prompt_sha256": prompt_digest,
        "source_yaml_sha256": yaml_digest,
    }
    panel["content_sha256"] = panel_content_sha256(panel)

    catalog_manifest = {
        "schema_version": "legacy-finance-panel-catalog.v1",
        "panel_id": PANEL_ID,
        "panel_version": PANEL_VERSION,
        "panel_content_sha256": panel["content_sha256"],
        "profile_count": 15,
        "profile_content_sha256_list": [
            item["content_sha256"] for item in profiles
        ],
        "source_yaml_sha256": yaml_digest,
        "source_prompt_sha256": prompt_digest,
        "selection_policy": "CLIENT_SELECTED",
        "import_state": "CANDIDATE",
        "adr": "ADR-0027-client-owned-roster-research-only-grok",
    }
    return {
        "catalog_root": str(root),
        "manifest": catalog_manifest,
        "panel": panel,
        "profiles": profiles,
        "transformations": transformations,
        "authoring_template": profile_authoring_template(),
    }


def materialize_finance_library_panel15_catalog(
    catalog_root: str | Path | None = None,
) -> dict[str, Any]:
    """Write snapshot/panel/manifest artifacts under the sealed catalog root."""

    built = build_finance_library_panel15_catalog(catalog_root)
    root = Path(built["catalog_root"])
    profiles_dir = root / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    for snapshot, transformation in zip(
        built["profiles"], built["transformations"], strict=True
    ):
        profile_dir = profiles_dir / snapshot["profile_id"]
        profile_dir.mkdir(parents=True, exist_ok=True)
        _write_canonical_json(profile_dir / "snapshot.json", snapshot)
        _write_canonical_json(
            profile_dir / "transformation-manifest.v1.json", transformation
        )
    _write_canonical_json(root / "panel-template.v1.json", built["panel"])
    _write_canonical_json(root / "catalog-manifest.v1.json", built["manifest"])
    _write_canonical_json(
        root / "profile-authoring-template.v1.json", built["authoring_template"]
    )
    return built


def _write_canonical_json(path: Path, value: Mapping[str, Any]) -> None:
    path.write_bytes(canonical_json(value) + b"\n")


def import_finance_panel15_into_registry(registry: Any, catalog_root: str | Path | None = None) -> list[Any]:
    """Register all 15 candidate snapshots into a ProfileRegistry."""

    built = build_finance_library_panel15_catalog(catalog_root)
    selections = []
    for snapshot in built["profiles"]:
        selections.append(registry.register(snapshot))
    return selections


def resolve_panel15_roster(
    *,
    selecting_client: Mapping[str, Any],
    selection_reason: str,
    catalog_root: str | Path | None = None,
    member_ids: list[str] | None = None,
    candidate_acknowledgement_reason: str = (
        "Pinned legacy CANDIDATE panel members used with explicit experimental acknowledgement."
    ),
) -> dict[str, Any]:
    """Resolve a CLIENT_SELECTED roster from the finance panel template."""

    built = build_finance_library_panel15_catalog(catalog_root)
    panel = built["panel"]
    profiles = {item["profile_id"]: item for item in built["profiles"]}
    wanted = list(member_ids) if member_ids is not None else [
        item["member_id"] for item in panel["members"]
    ]
    members = []
    for member_id in wanted:
        panel_member = next(
            (item for item in panel["members"] if item["member_id"] == member_id),
            None,
        )
        if panel_member is None:
            raise LegacyFinanceCatalogError(f"unknown panel member_id: {member_id}")
        snapshot = profiles[member_id]
        members.append(
            {
                "member_id": member_id,
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "qualification_state": snapshot["qualification_state"],
                "mission": snapshot["mission"],
                "focus": panel_member["default_focus"],
                "starter_queries": list(panel_member["starter_queries"]),
            }
        )
    topology = infer_roster_topology(members)
    return build_roster(
        roster_id=f"{PANEL_ID}:{hashlib.sha256(''.join(wanted).encode()).hexdigest()[:12]}",
        topology=topology,
        selecting_client=selecting_client,
        members=members,
        selection_reason=selection_reason,
        panel_ref={
            "panel_id": panel["panel_id"],
            "version": panel["version"],
            "content_sha256": panel["content_sha256"],
        }
        if topology == "PANEL"
        else None,
        panel_non_substitutability_reason=(
            panel["non_substitutability_reason"] if topology == "PANEL" else None
        ),
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason=candidate_acknowledgement_reason,
    )
