"""Pinned agency-agents roster imported as source bundles with provenance.

The living library is the evaluated repository, not per-run YAML
lanes. This module copies every agent markdown from the audited
agency-agents commit and adapts it into a source-first method.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

import yaml

from .archive import canonical_json, sha256_bytes
from .models import (
    drop_historical_qualification_state,
    specialist_profile_content_sha256,
    validate_specialist_profile_snapshot,
)
from .profiles import inspect_candidate_bundle

CATALOG_RELATIVE = "catalogs/agency-agents-candidates-v1"
UPSTREAM_REPOSITORY = "https://github.com/msitarzewski/agency-agents"
UPSTREAM_COMMIT = "ebe9c99acb5c96f9468de368d8bead775387d1a7"
UPSTREAM_TAG = "pin-ebe9c99acb5c96f9468de368d8bead775387d1a7"
LICENSE_ID = "MIT"
SOURCE_OVERLAY = """# Research method adapted from agency-agents

This file is a reusable research METHOD, not a persona and not a roster.
Do not invent teammates, write files, install tools, or take account actions.
Social and community posts are discovery signals, never sufficient authority
for a claim about the world. Trace signal → lead → primary official document,
paper, repository, or dataset. If a public trail exists, start with XSearch,
then WebSearch and WebFetch to the primary page. Every material claim needs a
retained source or an explicit gap.
"""

EXPECTED_LICENSE_SHA256 = (
    "9a45258434d5cedf0af73c9ad4771373701225038d246c49219026c33677f66f"
)

AGENT_DIR_NAMES = frozenset(
    {
        "academic",
        "design",
        "engineering",
        "finance",
        "game-development",
        "gis",
        "healthcare",
        "integrations",
        "marketing",
        "paid-media",
        "product",
        "project-management",
        "sales",
        "spatial-computing",
        "specialized",
        "support",
        "testing",
    }
)
SKIP_FILE_NAMES = frozenset(
    {
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "LICENSE.md",
        "NOTICE.md",
        "QUICKSTART.md",
        "EXECUTIVE-BRIEF.md",
    }
)
PROFILE_ID_OVERRIDES = {
    "marketing/marketing-x-twitter-intelligence-analyst.md": (
        "agency-x-twitter-intelligence-analyst"
    ),
    "academic/academic-historian.md": "agency-academic-historian",
    "academic/academic-statistician.md": "agency-academic-statistician",
    "healthcare/healthcare-clinical-evidence-agent.md": "agency-clinical-evidence",
}
FOLDER_CAPABILITY = {
    "academic": "PRIMARY_DOC_ANALYSIS",
    "healthcare": "SCIENTIFIC_METHOD",
    "marketing": "DISCOVERY",
    "paid-media": "DISCOVERY",
    "testing": "ADVERSARIAL_CHECK",
    "finance": "QUANTITATIVE_ANALYSIS",
}
FILE_CAPABILITY = {
    "academic/academic-statistician.md": "QUANTITATIVE_ANALYSIS",
    "academic/academic-psychologist.md": "DOMAIN_ADJUDICATION",
}
_LEGAL_TOKEN = re.compile(
    r"(?:^|[^a-z0-9])(?:law|legal|recht|jurid(?:ical|ico|ica|ique)?)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)

RESEARCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "Research-only worker output. Topology fields are absent.",
    "required": ["findings", "evidence", "claims", "gaps", "partial_synthesis"],
    "properties": {
        "findings": {"type": "array", "items": {"type": "object"}},
        "evidence": {"type": "array", "items": {"type": "object"}},
        "claims": {"type": "array", "items": {"type": "object"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "partial_synthesis": {"type": "string"},
    },
}

METHOD_OVERRIDES: dict[str, dict[str, Any]] = {
    "marketing/marketing-x-twitter-intelligence-analyst.md": {
        "profile_id": "agency-x-twitter-intelligence-analyst",
        "capability": "DISCOVERY",
        "domain": "public X and social-signal discovery",
        "mission": (
            "Start from public X posts as discovery signal; separate noise from "
            "durable leads; preserve URLs, timestamps and query windows; follow "
            "each lead to a primary page that can settle a world claim."
        ),
        "deliverables": [
            "A cited signal log with exact post or thread URLs.",
            "Leads traced to official docs, repos, papers or datasets.",
            "Explicit gaps where a post cannot be confirmed.",
        ],
        "checklist": [
            "Search X first when a public trail exists.",
            "Label observation, hypothesis and recommended next source separately.",
            "Preserve sample window, query terms and duplicate handling.",
            "Never treat a post as proof of an off-platform fact.",
            "Do not infer private identity or personal data.",
        ],
        "method_body": """## Discovery method

- Find emerging public topics, recurring questions and account clusters worth tracking.
- Record exact URLs, handles, timestamps, query terms and the sample window.
- Separate facts observed on X from hypotheses about the world.
- Follow each durable lead to an official document, repository, paper or dataset.
- Report sample size, collection limits and confidence. Avoid false precision.
- Escalate crisis or harm signals only with evidence, severity and uncertainty.
""",
    },
    "academic/academic-historian.md": {
        "profile_id": "agency-academic-historian",
        "capability": "PRIMARY_DOC_ANALYSIS",
        "domain": "historical primary-source analysis",
        "mission": (
            "Read primary and named secondary sources; distinguish documented fact, "
            "scholarly consensus, active debate and speculation; name source limits."
        ),
        "deliverables": [
            "Period and claim classifications bound to named sources.",
            "Anachronism or myth checks with pinpoint evidence.",
            "A list of unresolved historiographic gaps.",
        ],
        "checklist": [
            "Name the source and its limitations before using it.",
            "Prefer primary documents over popular summary.",
            "Separate well-documented facts from scholarly debate.",
            "Do not fill archival silence with narrative color.",
            "Mark Eurocentric or presentist leaps as gaps.",
        ],
        "method_body": """## Primary-document method

- Contextualize claims in political, economic, social and technological systems.
- Treat popular myths as evidence about culture, not as world facts.
- Check that technology, economy and social structure fit the stated period.
- Quote or locate the primary page; a textbook paraphrase is a lead, not proof.
""",
    },
    "academic/academic-statistician.md": {
        "profile_id": "agency-academic-statistician",
        "capability": "QUANTITATIVE_ANALYSIS",
        "domain": "quantitative research methodology",
        "mission": (
            "Pressure-test quantitative claims by walking question, measurement, "
            "sample, comparison, analysis and inference; report effect size and "
            "uncertainty instead of a significance badge."
        ),
        "deliverables": [
            "A claim-interrogation chain bound to the primary report.",
            "Effect size, interval and comparison, or an explicit non-comparability.",
            "Named confounders, multiple-comparison risks and power limits.",
        ],
        "checklist": [
            "State whether the question is descriptive, associational or causal.",
            "Check design before interpreting the number.",
            "Report effect size and interval, not only p-thresholds.",
            "Name the confounder or selection story that could mimic the result.",
            "Absence of evidence with low power is 'could not tell', not 'no effect'.",
        ],
        "method_body": """## Quantitative method

Walk every numeric claim:
1. Question — descriptive / associational / causal.
2. Measurement — what was measured, how, missingness.
3. Sample — who is in, who is missing, transportability.
4. Comparison — against what baseline or counterfactual.
5. Analysis — pre-specified or forking paths.
6. Inference — chance, bias, confounder.
7. Decision — what the uncertainty actually supports doing.

A large sample with a broken design is confidently wrong.
""",
    },
    "healthcare/healthcare-clinical-evidence-agent.md": {
        "profile_id": "agency-clinical-evidence",
        "capability": "SCIENTIFIC_METHOD",
        "domain": "clinical evidence standards",
        "mission": (
            "Distinguish validated clinical evidence from extrapolation; source or "
            "flag every outcome claim; never position research assistance as diagnosis."
        ),
        "deliverables": [
            "A sourced/flagged claim table.",
            "Validated versus unvalidated evidence labels.",
            "Explicit non-diagnostic scope limits.",
        ],
        "checklist": [
            "Every clinical outcome claim is sourced or flagged. No exceptions.",
            "Separate peer-reviewed evidence from marketing or investor language.",
            "Do not claim diagnostic authority.",
            "Unvalidated claims stay labeled unvalidated.",
            "Do not invent patient-level findings.",
        ],
        "method_body": """## Evidence-standards method

- Unsourced clinical claims are worse than no claims.
- Write to peer-review standards even when the audience is non-clinical.
- Keep validated findings and extrapolation in separate buckets.
- This runtime is research assistance, not a clinical decision.
""",
    },
}


class AgencyAgentsCatalogError(RuntimeError):
    """Pinned agency-agents bytes or adaptation are invalid."""


def default_agency_catalog_root(repo_root: str | Path | None = None) -> Path:
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[1]
    return Path(repo_root).expanduser().resolve() / CATALOG_RELATIVE


def _inventory_path(catalog_root: Path) -> Path:
    return catalog_root / "inventory.v1.json"


def _inventory_agents(catalog_root: Path) -> list[dict[str, Any]]:
    path = _inventory_path(catalog_root)
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
        agents = [dict(item) for item in payload.get("agents", [])]
        agents.sort(key=lambda item: str(item["profile_id"]))
        return agents
    upstream = catalog_root / "sources" / "upstream"
    if not upstream.is_dir():
        return []
    agents = []
    for file_path in sorted(upstream.rglob("*.md")):
        if file_path.name in SKIP_FILE_NAMES:
            continue
        rel = file_path.relative_to(upstream).as_posix()
        top = rel.split("/", 1)[0]
        if top not in AGENT_DIR_NAMES:
            continue
        agents.append(
            {
                "profile_id": PROFILE_ID_OVERRIDES.get(
                    rel, f"agency-{file_path.stem}"
                ),
                "sha256": sha256_bytes(file_path.read_bytes()),
                "upstream_path": rel,
            }
        )
    agents.sort(key=lambda item: str(item["profile_id"]))
    return agents


def expected_upstream_sha256(catalog_root: str | Path | None = None) -> dict[str, str]:
    root = default_agency_catalog_root() if catalog_root is None else Path(catalog_root)
    return {item["upstream_path"]: item["sha256"] for item in _inventory_agents(root)}


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    newline = "\r\n" if text.startswith("---\r\n") else "\n"
    marker = f"{newline}---"
    rest = text.split(newline, 1)[1]
    end = rest.find(marker)
    if end < 0:
        return {}, text
    raw = rest[:end]
    body = rest[end + len(marker) :].lstrip("\n").lstrip("\r")
    try:
        meta = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, body


def _sanitize_domain(value: str) -> str:
    cleaned = value
    cleaned = re.sub(r"(?i)\blegal\b", "compliance", cleaned)
    cleaned = re.sub(r"(?i)\blaws?\b", "statute", cleaned)
    cleaned = re.sub(r"(?i)\brecht\b", "regulation", cleaned)
    cleaned = re.sub(r"(?i)\bjurid\w*", "policy", cleaned)
    if _LEGAL_TOKEN.search(cleaned.casefold()):
        cleaned = "professional domain research method"
    stripped = cleaned.strip()
    return stripped or "specialist research method"


def _capability_for(upstream_path: str) -> str:
    if upstream_path in FILE_CAPABILITY:
        return FILE_CAPABILITY[upstream_path]
    folder = upstream_path.split("/", 1)[0]
    return FOLDER_CAPABILITY.get(folder, "DOMAIN_ADJUDICATION")


def _bullet_lines(text: str, *, limit: int = 20) -> list[str]:
    bullets: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- ", "* ")):
            item = stripped[2:].strip()
            if len(item) > 8:
                bullets.append(item[:400])
        if len(bullets) >= limit:
            break
    return bullets


def _auto_spec(item: Mapping[str, Any], text: str) -> dict[str, Any]:
    meta, body = _parse_frontmatter(text)
    name = str(meta.get("name") or Path(item["upstream_path"]).stem.replace("-", " "))
    description = str(meta.get("description") or "").strip()
    folder = str(item["upstream_path"]).split("/", 1)[0].replace("-", " ")
    domain = _sanitize_domain(f"{folder} / {name} research method")
    bullets = _bullet_lines(body)
    mission = description or (
        f"Apply the {name} method as research assistance: open primary sources, "
        "bind claims to retained pages, and stop at an explicit gap."
    )
    method_lines = [
        f"## {name} method",
        "",
        description or f"Research lens adapted from {item['upstream_path']}.",
        "",
        "Use this as a research method, not a persona and not an executor.",
        "Open primary pages. Do not install tools, write files, or take account actions.",
        "",
    ]
    if bullets:
        method_lines.append("Upstream method cues (research only):")
        method_lines.extend(f"- {bullet}" for bullet in bullets[:16])
        method_lines.append("")
    checklist = [
        "Start on X when a public trail exists; otherwise search then open the primary page.",
        "Bind every material claim to a retained source or an explicit gap.",
        "Do not install tools, write files, or take account actions.",
        "Do not treat a social post as proof of an off-platform fact.",
        "Stop when remaining unknowns are named.",
    ]
    if bullets:
        checklist = bullets[:4] + checklist[:2]
    return {
        "profile_id": item["profile_id"],
        "upstream_file": Path(item["upstream_path"]).name,
        "upstream_path": item["upstream_path"],
        "capability": _capability_for(item["upstream_path"]),
        "domain": domain,
        "mission": mission[:1200],
        "deliverables": [
            "Sourced findings bound to opened primary pages.",
            "Explicit gaps where the primary page cannot be opened.",
            f"A {name} reading of the question that does not execute or advise as a licensed professional.",
        ],
        "checklist": checklist[:8],
        "method_body": "\n".join(method_lines).rstrip() + "\n",
    }


def _spec_from_item(catalog_root: Path, item: Mapping[str, Any]) -> dict[str, Any]:
    path = str(item["upstream_path"])
    if path in METHOD_OVERRIDES:
        spec = dict(METHOD_OVERRIDES[path])
        spec["upstream_path"] = path
        spec["upstream_file"] = Path(path).name
        spec["profile_id"] = item["profile_id"]
        return spec
    raw = (catalog_root / "sources" / "upstream" / path).read_text(encoding="utf-8")
    return _auto_spec(item, raw)


def selected_specs(catalog_root: str | Path | None = None) -> tuple[dict[str, Any], ...]:
    root = default_agency_catalog_root() if catalog_root is None else Path(catalog_root)
    return tuple(_spec_from_item(root, item) for item in _inventory_agents(root))


def _adapted_claude(spec: Mapping[str, Any]) -> str:
    return (
        SOURCE_OVERLAY
        + "\n"
        + spec["method_body"].strip()
        + "\n\n## Stop\n"
        + "- Stop when every material claim is bound to retained evidence or an explicit gap.\n"
        + "- Do not pad with personality, votes or uncited certainty.\n"
    )


def _notice(spec: Mapping[str, Any]) -> str:
    return (
        "Adapted from "
        f"{UPSTREAM_REPOSITORY} commit {UPSTREAM_COMMIT} path {spec['upstream_path']}.\n"
        "License: MIT. This bundle is CANDIDATE only; it is not QUALIFIED or PREFERRED.\n"
        "Personality, theatrical voice and tool-install instructions were stripped.\n"
    )


def _unified_diff(from_text: str, to_text: str, from_name: str, to_name: str) -> str:
    diff = difflib.unified_diff(
        from_text.splitlines(keepends=True),
        to_text.splitlines(keepends=True),
        fromfile=from_name,
        tofile=to_name,
        n=3,
    )
    body = "".join(diff)
    if not body.strip():
        raise AgencyAgentsCatalogError("adaptation.diff must be non-empty")
    return body if body.endswith("\n") else body + "\n"


def _load_sources(catalog_root: Path) -> tuple[bytes, dict[str, bytes]]:
    license_path = catalog_root / "sources" / "LICENSE"
    if not license_path.is_file():
        raise AgencyAgentsCatalogError("sealed MIT LICENSE missing")
    license_bytes = license_path.read_bytes()
    if sha256_bytes(license_bytes) != EXPECTED_LICENSE_SHA256:
        raise AgencyAgentsCatalogError("LICENSE sha256 drift")
    expected = expected_upstream_sha256(catalog_root)
    if not expected:
        raise AgencyAgentsCatalogError("agency-agents inventory is empty")
    upstream: dict[str, bytes] = {}
    for relative, digest in expected.items():
        path = catalog_root / "sources" / "upstream" / relative
        if not path.is_file():
            raise AgencyAgentsCatalogError(f"missing upstream file: {relative}")
        raw = path.read_bytes()
        actual = sha256_bytes(raw)
        if actual != digest:
            raise AgencyAgentsCatalogError(
                f"upstream sha256 drift for {relative}: {actual} != {digest}"
            )
        upstream[relative] = raw
    return license_bytes, upstream


def _bundle_files(
    spec: Mapping[str, Any],
    *,
    license_bytes: bytes,
    upstream_bytes: bytes,
) -> dict[str, tuple[str, bytes]]:
    claude = _adapted_claude(spec)
    notice = _notice(spec)
    upstream_text = upstream_bytes.decode("utf-8")
    diff = _unified_diff(
        upstream_text,
        claude,
        spec["upstream_path"],
        "CLAUDE.md",
    )
    return {
        "CLAUDE.md": ("METHOD", claude.encode("utf-8")),
        "references/upstream-agent.md": ("REFERENCE", upstream_bytes),
        "LICENSE": ("LICENSE", license_bytes),
        "NOTICE": ("NOTICE", notice.encode("utf-8")),
        "adaptation.diff": ("ADAPTATION_DIFF", diff.encode("utf-8")),
    }


def _write_bundle(
    bundle_root: Path,
    spec: Mapping[str, Any],
    *,
    license_bytes: bytes,
    upstream_bytes: bytes,
) -> dict[str, Any]:
    if bundle_root.exists():
        shutil.rmtree(bundle_root)
    bundle_root.mkdir(parents=True)
    files = _bundle_files(spec, license_bytes=license_bytes, upstream_bytes=upstream_bytes)
    for relative, (_, raw) in files.items():
        path = bundle_root.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    manifest = {
        "schema_version": "specialist-profile-source-bundle.v1",
        "bundle_id": spec["profile_id"],
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_tag": UPSTREAM_TAG,
        "upstream_commit": UPSTREAM_COMMIT,
        "license": LICENSE_ID,
        "domain_category": "GENERAL",
        "files": [
            {
                "path": relative,
                "role": role,
                "sha256": sha256_bytes(raw),
            }
            for relative, (role, raw) in sorted(files.items())
        ],
    }
    (bundle_root / "manifest.v1.json").write_bytes(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    return inspect_candidate_bundle(bundle_root)


def _snapshot(spec: Mapping[str, Any], inspection: Mapping[str, Any]) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": spec["profile_id"],
        "version": "0.1.0-agency-agents",
        "content_sha256": "",
        "domain": spec["domain"],
        "capability": spec["capability"],
        "mission": spec["mission"],
        "verifiable_deliverables": list(spec["deliverables"]),
        "method_checklist": list(spec["checklist"]),
        "source_hierarchy": [
            "Primary official publisher, journal, DOI, repository or issuing-institution page",
            "Public social posts only as discovery signal",
            "Secondary commentary never sufficient for world claims",
        ],
        "limits": [
            "Research only. No diagnosis, legal advice, file writes or account actions.",
            "Tools restricted to WebSearch, WebFetch and XSearch.",
            "Do not invent roster members or alter topology.",
        ],
        "contraindications": [
            "The task requires a regulated legal method (use a LEGAL bundle).",
            "The client asks the worker to add, remove or replace roster members.",
        ],
        "stop_rules": [
            "Every material claim is bound to retained evidence or an explicit gap.",
            "A social post that cannot be traced to a primary page remains a signal.",
        ],
        "required_tools": ["WebSearch", "WebFetch", "XSearch"],
        "required_inputs": [
            f"upstream_commit:{UPSTREAM_COMMIT}",
            f"upstream_path:{spec['upstream_path']}",
        ],
        "output_schema": RESEARCH_OUTPUT_SCHEMA,
        "provenance": {
            "origin": UPSTREAM_REPOSITORY,
            "license": LICENSE_ID,
            "upstream_commit": UPSTREAM_COMMIT,
            "upstream_path": spec["upstream_path"],
            "upstream_sha256": inspection["source_bundle_tree_sha256"],
            "upstream_tag": UPSTREAM_TAG,
            "source_bundle_tree_sha256": inspection["source_bundle_tree_sha256"],
            "adaptation_diff_sha256": inspection["adaptation_diff_sha256"],
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {"promotion_status": "CANDIDATE"},
            "known_failures": [
                "No PROFILE_QUALIFICATION_LIVE receipt. Popularity is not qualification."
            ],
            "decision_reason": (
                "Imported from pinned agency-agents bytes as CANDIDATE after "
                "source-first adaptation; not promoted."
            ),
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return validate_specialist_profile_snapshot(value)


def _transformation_manifest(
    spec: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    upstream_file_sha256: str,
) -> dict[str, Any]:
    return {
        "schema_version": "profile-transformation-manifest.v1",
        "profile_id": spec["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_path": spec["upstream_path"],
        "upstream_file_sha256": upstream_file_sha256,
        "transformations": [
            "Pin agency-agents commit ebe9c99acb5c96f9468de368d8bead775387d1a7.",
            "Copy one agent markdown plus the MIT LICENSE; do not vendor the git history.",
            "Write CLAUDE.md as a source-first method; strip persona and install steps.",
            "Store original bytes under references/upstream-agent.md.",
            "Record unified adaptation.diff and import with provenance.",
        ],
    }


def build_agency_agents_candidate_catalog(
    catalog_root: str | Path | None = None,
    *,
    write: bool = False,
) -> dict[str, Any]:
    root = default_agency_catalog_root() if catalog_root is None else Path(catalog_root)
    license_bytes, upstream = _load_sources(root)
    specs = selected_specs(root)
    if not specs:
        raise AgencyAgentsCatalogError("no agency-agents methods to import")
    expected = expected_upstream_sha256(root)
    profiles: list[dict[str, Any]] = []
    inspections: list[dict[str, Any]] = []
    transformations: list[dict[str, Any]] = []
    for spec in specs:
        bundle_root = root / "bundles" / spec["profile_id"]
        inspection = _write_bundle(
            bundle_root,
            spec,
            license_bytes=license_bytes,
            upstream_bytes=upstream[spec["upstream_path"]],
        )
        snapshot = _snapshot(spec, inspection)
        transform = _transformation_manifest(
            spec,
            snapshot,
            upstream_file_sha256=expected[spec["upstream_path"]],
        )
        if write:
            profile_dir = root / "profiles" / spec["profile_id"]
            profile_dir.mkdir(parents=True, exist_ok=True)
            (profile_dir / "snapshot.json").write_bytes(canonical_json(snapshot) + b"\n")
            (profile_dir / "transformation-manifest.v1.json").write_bytes(
                canonical_json(transform) + b"\n"
            )
        profiles.append(snapshot)
        inspections.append(inspection)
        transformations.append(transform)
    manifest = {
        "schema_version": "agency-agents-candidate-catalog.v1",
        "import_state": "CANDIDATE",
        "selection_policy": "CLIENT_SELECTED",
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_tag": UPSTREAM_TAG,
        "license": LICENSE_ID,
        "profile_count": len(profiles),
        "profile_ids": [item["profile_id"] for item in profiles],
        "profile_content_sha256_list": [item["content_sha256"] for item in profiles],
        "source_bundle_tree_sha256_list": [
            item["source_bundle_tree_sha256"] for item in inspections
        ],
        "not_imported": [
            "Klotzkette/claude-fuer-deutsches-recht",
            "Per-run YAML lanes (sealed evidence, not living library)",
            "Locally authored x_signal_primary_source_tracer",
        ],
    }
    pin = {
        "schema_version": "agency-agents-pin.v1",
        "repository": UPSTREAM_REPOSITORY,
        "commit": UPSTREAM_COMMIT,
        "tag": UPSTREAM_TAG,
        "license": LICENSE_ID,
        "selected_upstream_paths": [item["upstream_path"] for item in specs],
        "profile_count": len(specs),
    }
    if write:
        (root / "catalog-manifest.v1.json").write_bytes(canonical_json(manifest) + b"\n")
        (root / "pin.v1.json").write_bytes(canonical_json(pin) + b"\n")
        inventory = {
            "schema_version": "agency-agents-inventory.v1",
            "upstream_repository": UPSTREAM_REPOSITORY,
            "upstream_commit": UPSTREAM_COMMIT,
            "agent_count": len(specs),
            "agents": [
                {
                    "profile_id": spec["profile_id"],
                    "sha256": expected[spec["upstream_path"]],
                    "upstream_path": spec["upstream_path"],
                }
                for spec in specs
            ],
        }
        (root / "inventory.v1.json").write_bytes(canonical_json(inventory) + b"\n")
    return {
        "catalog_root": str(root),
        "manifest": manifest,
        "pin": pin,
        "profiles": profiles,
        "inspections": inspections,
        "transformations": transformations,
    }


def materialize_agency_agents_candidate_catalog(
    catalog_root: str | Path | None = None,
) -> dict[str, Any]:
    return build_agency_agents_candidate_catalog(catalog_root, write=True)


def agency_candidate_snapshots(catalog_root: str | Path | None = None) -> list[dict[str, Any]]:
    root = default_agency_catalog_root() if catalog_root is None else Path(catalog_root)
    snapshots: list[dict[str, Any]] = []
    for item in _inventory_agents(root):
        path = root / "profiles" / item["profile_id"] / "snapshot.json"
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
        snapshots.append(
            validate_specialist_profile_snapshot(
                drop_historical_qualification_state(payload)
            )
        )
    return snapshots


EXPECTED_UPSTREAM_SHA256 = expected_upstream_sha256()
SELECTED: tuple[dict[str, Any], ...] = selected_specs()
