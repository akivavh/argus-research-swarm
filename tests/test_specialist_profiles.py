from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import jsonschema

from research_swarm.archive import canonical_json
from research_swarm.catalog import Catalog
from research_swarm.models import (
    RouteValidationError,
    specialist_profile_content_sha256,
    validate_specialist_profile_snapshot,
)
from research_swarm.profiles import (
    ProfileRegistry,
    ProfileRegistryError,
    inspect_candidate_bundle,
)


def identity(value: dict[str, Any]) -> dict[str, str]:
    row = {
        key: value[key]
        for key in ("profile_id", "version", "content_sha256")
    }
    if "qualification_state" in value:
        row["qualification_state"] = value["qualification_state"]
    return row


def semantic_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def profile(
    *,
    profile_id: str = "systematic-reviewer",
    version: str = "1.0.0",
    capability: str = "SCIENTIFIC_METHOD",
    domain: str = "scientific literature",
    required_tools: list[str] | None = None,
    required_inputs: list[str] | None = None,
    upstream_sha256: str | None = None,
) -> dict[str, Any]:
    output_schema = {"type": "object", "required": ["assessment"]}
    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": profile_id,
        "version": version,
        "content_sha256": "",
        "domain": domain,
        "capability": capability,
        "mission": "Assess methods against a reproducible checklist.",
        "verifiable_deliverables": ["A bounded method assessment."],
        "method_checklist": ["Identify design.", "Check limitations."],
        "source_hierarchy": ["Primary study", "Registered protocol"],
        "limits": ["Do not infer missing data."],
        "contraindications": ["The question is outside this domain."],
        "stop_rules": ["No novel primary-source action remains."],
        "required_tools": required_tools or ["WebSearch", "WebFetch"],
        "required_inputs": required_inputs or [],
        "output_schema": output_schema,
        "provenance": {
            "origin": "clean-room local profile",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": upstream_sha256,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {},
            "known_failures": [],
            "decision_reason": "Method snapshot.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


def legal_profile(**overrides: Any) -> dict[str, Any]:
    value = profile(
        profile_id="german-law-source-tracer",
        capability="DOMAIN_ADJUDICATION",
        domain="German law",
    )
    value.update(
        {
            "jurisdiction": "DE + applicable EU law",
            "regulated_domain": "LEGAL",
            "legal_as_of": "2026-08-13",
            "source_verified_at": "2026-08-13T18:00:00+00:00",
            "requalification_due": "2026-11-13",
            "authorized_data_classes": ["PUBLIC"],
            "human_review_required": True,
            "official_source_policy": {
                "primary_sources_required": True,
                "currentness_verification_required": True,
                "pinpoint_citations_required": True,
                "unverified_currentness_disposition": "FOLLOWUP_REQUIRED",
            },
        }
    )
    value.update(overrides)
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


def write_candidate_source_bundle(root: Path) -> dict[str, Any]:
    root.mkdir(parents=True)
    files: dict[str, tuple[str, bytes]] = {
        "CLAUDE.md": ("METHOD", b"Synthetic legal method fixture.\n"),
        "references/source-policy.md": (
            "REFERENCE",
            b"Use official primary sources and preserve currentness gaps.\n",
        ),
        "LICENSE": ("LICENSE", b"Synthetic permissive fixture license.\n"),
        "NOTICE": ("NOTICE", b"Synthetic fixture; no upstream content.\n"),
        "adaptation.diff": (
            "ADAPTATION_DIFF",
            b"Synthetic adaptation record for tests only.\n",
        ),
    }
    for relative, (_, raw) in files.items():
        path = root.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    manifest = {
        "schema_version": "specialist-profile-source-bundle.v1",
        "bundle_id": "synthetic-german-law-method",
        "upstream_repository": "https://example.invalid/synthetic/legal-methods",
        "upstream_tag": "fixture-v1",
        "upstream_commit": "a" * 40,
        "license": "Synthetic-Test-License",
        "domain_category": "LEGAL",
        "files": [
            {
                "path": relative,
                "role": role,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            for relative, (role, raw) in sorted(files.items())
        ],
    }
    (root / "manifest.v1.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    return manifest


def bundle_candidate(bundle_root: Path) -> dict[str, Any]:
    inspection = inspect_candidate_bundle(bundle_root)
    value = legal_profile()
    value["provenance"] = {
        "origin": inspection["upstream_repository"],
        "license": inspection["license"],
        "upstream_commit": inspection["upstream_commit"],
        "upstream_path": "synthetic/legal-method",
        "upstream_sha256": inspection["source_bundle_tree_sha256"],
        "upstream_tag": inspection["upstream_tag"],
        "source_bundle_tree_sha256": inspection["source_bundle_tree_sha256"],
        "adaptation_diff_sha256": inspection["adaptation_diff_sha256"],
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


def qualify_candidate(
    registry: ProfileRegistry,
    candidate: dict[str, Any],
    *,
    version: str = "1.1.0",
    run_id: str = "qualification-run-1",
) -> dict[str, Any]:
    registry.register(candidate)
    return candidate


def test_registry_selects_by_domain_and_version(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    first = profile(profile_id="ranked", version="1.0.0")
    second = profile(profile_id="ranked", version="1.2.0")
    other = profile(profile_id="other")
    registry.register(first)
    registry.register(second)
    registry.register(other)
    selected = registry.select(
        "SCIENTIFIC_METHOD",
        "Assess the scientific study and literature.",
        required_tools=("WebSearch", "WebFetch"),
    )
    assert selected is not None
    assert selected.snapshot["profile_id"] == "ranked"
    assert selected.snapshot["version"] == "1.2.0"
    assert "qualification_state" not in selected.profile_ref(
        "Needed for study-method adjudication."
    )


def test_registry_filters_domain_capability_tools_and_inputs(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    registry.register(
        profile(required_tools=["WebSearch", "WebFetch"], required_inputs=["root claim"])
    )
    assert registry.select(
        "QUANTITATIVE_ANALYSIS",
        "scientific literature",
        required_tools=("WebSearch", "WebFetch"),
        required_inputs=("root claim",),
    ) is None
    assert registry.select(
        "SCIENTIFIC_METHOD",
        "German contract law",
        required_tools=("WebSearch", "WebFetch"),
        required_inputs=("root claim",),
    ) is None
    assert registry.select(
        "SCIENTIFIC_METHOD",
        "scientific literature",
        required_tools=("WebSearch",),
        required_inputs=("root claim",),
    ) is None
    assert registry.select(
        "SCIENTIFIC_METHOD",
        "scientific literature",
        required_tools=("WebSearch", "WebFetch"),
    ) is None


def test_external_bytes_enter_only_as_hash_bound_import(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    raw = b"third-party roster entry treated only as candidate input"
    digest = hashlib.sha256(raw).hexdigest()
    candidate = profile(upstream_sha256=digest)
    assert registry.import_candidate_bytes(raw, candidate).snapshot == candidate
    assert (tmp_path / "imports" / f"candidate-{digest}.bin").read_bytes() == raw
    stored = registry.select(
        "SCIENTIFIC_METHOD",
        "scientific literature",
        required_tools=("WebSearch", "WebFetch"),
    )
    assert stored is not None
    assert "qualification_state" not in stored.snapshot

    bad_hash = profile(profile_id="bad-hash", upstream_sha256="0" * 64)
    with pytest.raises(ProfileRegistryError, match="does not match"):
        registry.import_candidate_bytes(raw, bad_hash)
    historical = profile(profile_id="historical-state", upstream_sha256=digest)
    historical["qualification_state"] = "QUALIFIED"
    historical["content_sha256"] = specialist_profile_content_sha256(historical)
    imported = registry.import_candidate_bytes(raw, historical)
    assert "qualification_state" not in imported.snapshot


def test_legal_profiles_require_currentness_privacy_and_human_review_metadata() -> None:
    snapshot = legal_profile()
    assert validate_specialist_profile_snapshot(snapshot) == snapshot
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "schemas"
        / "specialist-profile-snapshot.v1.schema.json"
    )
    if schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(snapshot, schema, format_checker=jsonschema.FormatChecker())

    missing = profile(
        profile_id="unsafe-legal-profile",
        domain="German law",
        capability="DOMAIN_ADJUDICATION",
    )
    with pytest.raises(RouteValidationError, match="legal specialist profiles require"):
        validate_specialist_profile_snapshot(missing)

    no_human = legal_profile(human_review_required=False)
    with pytest.raises(RouteValidationError, match="human_review_required=true"):
        validate_specialist_profile_snapshot(no_human)

    stale_schedule = legal_profile(requalification_due="2026-08-12")
    with pytest.raises(RouteValidationError, match="cannot precede source_verified_at"):
        validate_specialist_profile_snapshot(stale_schedule)

    weak_sources = legal_profile(
        official_source_policy={
            "primary_sources_required": False,
            "currentness_verification_required": True,
            "pinpoint_citations_required": True,
            "unverified_currentness_disposition": "FOLLOWUP_REQUIRED",
        }
    )
    with pytest.raises(RouteValidationError, match="primary, current, pinpoint"):
        validate_specialist_profile_snapshot(weak_sources)


def test_legal_profile_selection_enforces_expiry_data_class_and_review_flag(
    tmp_path: Path,
) -> None:
    registry = ProfileRegistry(tmp_path)
    candidate = legal_profile(capability="SCIENTIFIC_METHOD")
    qualified = qualify_candidate(
        registry,
        candidate,
    )

    selected = registry.select(
        "SCIENTIFIC_METHOD",
        "German law",
        required_tools=("WebSearch", "WebFetch"),
        selection_date="2026-11-13",
        data_class="PUBLIC",
    )
    assert selected is not None
    assert selected.snapshot == qualified
    assert selected.human_review_required is True
    assert selected.authorized_data_classes == ("PUBLIC",)
    assert selected.requalification_due == "2026-11-13"
    assert selected.profile_ref("Legal method is required.")["human_review_required"] is True

    assert registry.select(
        "SCIENTIFIC_METHOD",
        "German law",
        required_tools=("WebSearch", "WebFetch"),
        selection_date="2026-11-14",
        data_class="PUBLIC",
    ) is None
    assert registry.select(
        "SCIENTIFIC_METHOD",
        "German law",
        required_tools=("WebSearch", "WebFetch"),
        selection_date="2026-11-13",
        data_class="CONFIDENTIAL",
    ) is None

    with pytest.raises(ProfileRegistryError, match="valid calendar date"):
        registry.select(
            "SCIENTIFIC_METHOD",
            "German law",
            selection_date="2026-02-30",
        )
    with pytest.raises(ProfileRegistryError, match="recognized legal data class"):
        registry.select(
            "SCIENTIFIC_METHOD",
            "German law",
            selection_date="2026-08-13",
            data_class="MODEL_DECIDES",
        )


def test_legal_human_review_requirement_is_archived_in_selection_receipt(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    run = catalog.start_run(
        {
            "schema_version": "research-request.v1",
            "question": "What does the current German rule establish?",
            "deliverable": "A source-bound legal research note.",
        },
        "owner",
        "client",
        "legal-selection-run",
    )
    archived = catalog.archive_profile_selection(
        run.run_id,
        "legal-branch",
        "legal-attempt",
        legal_profile(),
        "A legal method is required.",
        "owner",
        "client",
    )
    assert archived["profile_ref"]["human_review_required"] is True
    receipt = json.loads(
        catalog.read_artifact(
            run.run_id,
            archived["selection_artifact"]["artifact_id"],
            "owner",
            "client",
        )["content"]
    )
    assert receipt["profile_ref"]["human_review_required"] is True


def test_bundle_provenance_is_all_or_nothing_and_single_byte_import_cannot_claim_it(
    tmp_path: Path,
) -> None:
    partial = profile()
    partial["provenance"]["upstream_tag"] = "v1"
    partial["content_sha256"] = specialist_profile_content_sha256(partial)
    with pytest.raises(RouteValidationError, match="must be supplied together"):
        validate_specialist_profile_snapshot(partial)

    bundle_root = tmp_path / "bundle"
    write_candidate_source_bundle(bundle_root)
    candidate = bundle_candidate(bundle_root)
    with pytest.raises(ProfileRegistryError, match="import_candidate_bundle"):
        ProfileRegistry(tmp_path / "registry").import_candidate_bytes(
            b"not a canonical bundle", candidate
        )

    inspection = inspect_candidate_bundle(bundle_root)
    undeclared_legal = profile(
        profile_id="employment-method-without-legal-guardrails",
        domain="German employment",
        capability="DOMAIN_ADJUDICATION",
    )
    undeclared_legal["provenance"] = {
        "origin": inspection["upstream_repository"],
        "license": inspection["license"],
        "upstream_commit": inspection["upstream_commit"],
        "upstream_path": "synthetic/employment-method",
        "upstream_sha256": inspection["source_bundle_tree_sha256"],
        "upstream_tag": inspection["upstream_tag"],
        "source_bundle_tree_sha256": inspection["source_bundle_tree_sha256"],
        "adaptation_diff_sha256": inspection["adaptation_diff_sha256"],
    }
    undeclared_legal["content_sha256"] = specialist_profile_content_sha256(
        undeclared_legal
    )
    with pytest.raises(ProfileRegistryError, match="regulated_domain=LEGAL"):
        ProfileRegistry(tmp_path / "employment-registry").import_candidate_bundle(
            bundle_root, undeclared_legal
        )


def test_candidate_bundle_is_canonical_sealed_and_never_professional(tmp_path: Path) -> None:
    bundle_root = tmp_path / "source"
    manifest = write_candidate_source_bundle(bundle_root)
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "schemas"
        / "specialist-profile-source-bundle.v1.schema.json"
    )
    if schema_path.is_file():
        bundle_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(bundle_schema)
        jsonschema.validate(manifest, bundle_schema)
    inspection = inspect_candidate_bundle(bundle_root)
    assert inspection["source_status"] == "CANDIDATE_SOURCE_ONLY_AFTER_REBASE"
    assert {item["role"] for item in inspection["files"]} >= {
        "MANIFEST",
        "METHOD",
        "REFERENCE",
        "LICENSE",
        "NOTICE",
        "ADAPTATION_DIFF",
    }
    candidate = bundle_candidate(bundle_root)
    registry = ProfileRegistry(tmp_path / "registry")
    assert registry.import_candidate_bundle(bundle_root, candidate).snapshot == candidate
    assert registry.get(candidate["profile_id"], candidate["version"]).snapshot == candidate
    selected = registry.select(
        "DOMAIN_ADJUDICATION",
        "German law",
        required_tools=("WebSearch", "WebFetch"),
        # Pin the clock to the fixture's last valid day; the requalification
        # cutoff would otherwise make this assertion expire with wall time.
        selection_date="2026-11-13",
    )
    assert selected is not None
    assert "qualification_state" not in selected.snapshot

    sealed_root = (
        tmp_path
        / "registry"
        / "imports"
        / f"b-{inspection['source_bundle_tree_sha256']}"
    )
    seal = json.loads((sealed_root / "seal-manifest.v1.json").read_text(encoding="utf-8"))
    assert seal["source_status"] == "CANDIDATE_SOURCE_ONLY_AFTER_REBASE"
    assert seal["candidate_profile"] == identity(candidate)
    assert (sealed_root / "f" / "CLAUDE.md").read_bytes() == (
        bundle_root / "CLAUDE.md"
    ).read_bytes()

    historical = bundle_candidate(bundle_root)
    historical["qualification_state"] = "QUALIFIED"
    historical["content_sha256"] = specialist_profile_content_sha256(historical)
    imported = registry.import_candidate_bundle(bundle_root, historical)
    assert "qualification_state" not in imported.snapshot


def test_candidate_bundle_rejects_changed_unlisted_duplicate_and_escaping_bytes(
    tmp_path: Path,
) -> None:
    changed_root = tmp_path / "changed"
    write_candidate_source_bundle(changed_root)
    candidate = bundle_candidate(changed_root)
    (changed_root / "CLAUDE.md").write_bytes(b"bytes changed after provenance inspection\n")
    with pytest.raises(ProfileRegistryError, match="bytes do not match manifest"):
        ProfileRegistry(tmp_path / "changed-registry").import_candidate_bundle(
            changed_root, candidate
        )

    unlisted_root = tmp_path / "unlisted"
    write_candidate_source_bundle(unlisted_root)
    (unlisted_root / "not-in-manifest.txt").write_text("unlisted", encoding="utf-8")
    with pytest.raises(ProfileRegistryError, match="inventory mismatch"):
        inspect_candidate_bundle(unlisted_root)

    duplicate_root = tmp_path / "duplicate"
    manifest = write_candidate_source_bundle(duplicate_root)
    manifest["files"].append(deepcopy(manifest["files"][0]))
    (duplicate_root / "manifest.v1.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")), encoding="utf-8"
    )
    with pytest.raises(ProfileRegistryError, match="duplicate source bundle path"):
        inspect_candidate_bundle(duplicate_root)

    escaping_root = tmp_path / "escaping"
    manifest = write_candidate_source_bundle(escaping_root)
    manifest["files"][0]["path"] = "../outside.md"
    (escaping_root / "manifest.v1.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")), encoding="utf-8"
    )
    with pytest.raises(ProfileRegistryError, match="unsafe source bundle path"):
        inspect_candidate_bundle(escaping_root)


def test_candidate_bundle_rejects_symlink_when_platform_allows_it(tmp_path: Path) -> None:
    bundle_root = tmp_path / "bundle"
    write_candidate_source_bundle(bundle_root)
    method_path = bundle_root / "CLAUDE.md"
    outside = tmp_path / "outside.md"
    outside.write_bytes(method_path.read_bytes())
    method_path.unlink()
    try:
        os.symlink(outside, method_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not available")
    with pytest.raises(ProfileRegistryError, match="symlink/reparse"):
        inspect_candidate_bundle(bundle_root)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction coverage")
def test_candidate_bundle_rejects_windows_junction_without_symlink_privilege(
    tmp_path: Path,
) -> None:
    bundle_root = tmp_path / "bundle"
    write_candidate_source_bundle(bundle_root)
    references = bundle_root / "references"
    source_bytes = (references / "source-policy.md").read_bytes()
    (references / "source-policy.md").unlink()
    references.rmdir()
    outside = tmp_path / "outside-references"
    outside.mkdir()
    sentinel = outside / "source-policy.md"
    sentinel.write_bytes(source_bytes)
    created = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(references), str(outside)],
        text=True,
        capture_output=True,
        check=False,
    )
    if created.returncode != 0:
        pytest.skip("junction creation is unavailable")
    try:
        assert not references.is_symlink()
        with pytest.raises(ProfileRegistryError, match="symlink/reparse"):
            inspect_candidate_bundle(bundle_root)
    finally:
        if references.exists():
            os.rmdir(references)
    assert sentinel.read_bytes() == source_bytes


def test_adapt_writes_a_new_immutable_version_and_keeps_the_old(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    original = profile()
    registry.register(original)
    adapted = profile(version="1.0.1")
    adapted["mission"] = "Assess an adapted method against a reproducible checklist."
    adapted["content_sha256"] = specialist_profile_content_sha256(adapted)
    stored = registry.adapt(original["profile_id"], original["version"], adapted)
    assert stored.snapshot == adapted
    assert registry.get(original["profile_id"], original["version"]).snapshot == original
    assert "qualification_state" not in stored.snapshot


def test_profile_identity_is_write_once(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    original = profile()
    registry.register(original)
    changed = deepcopy(original)
    changed["mission"] = "A different method under the same identity."
    changed["content_sha256"] = specialist_profile_content_sha256(changed)
    with pytest.raises(ProfileRegistryError, match="immutable profile collision"):
        registry.register(changed)


def test_register_strips_historical_qualification_state(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    historical = profile()
    historical["qualification_state"] = "QUALIFIED"
    historical["content_sha256"] = specialist_profile_content_sha256(historical)
    stored = registry.register(historical)
    assert "qualification_state" not in stored.snapshot
    assert registry.select(
        "SCIENTIFIC_METHOD",
        "scientific literature",
        required_tools=("WebSearch", "WebFetch"),
    ) is not None


def test_qualification_verbs_are_removed_from_the_registry() -> None:
    assert not hasattr(ProfileRegistry, "qualify")
    assert not hasattr(ProfileRegistry, "prefer")
    assert not hasattr(ProfileRegistry, "retire")


def test_concurrent_replay_registers_one_immutable_snapshot(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    snapshot = profile()
    with ThreadPoolExecutor(max_workers=8) as pool:
        selections = list(pool.map(lambda _: registry.register(snapshot), range(32)))
    assert {item.snapshot["content_sha256"] for item in selections} == {
        snapshot["content_sha256"]
    }
    assert len(list((tmp_path / "profiles").glob("profile-*.json"))) == 1


def test_concurrent_cli_processes_replay_one_registry_identity(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    snapshot_path = tmp_path / "candidate.json"
    snapshot = profile()
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "research_swarm.cli",
        "--root",
        str(root),
        "profiles",
        "register",
        "--snapshot",
        "@" + str(snapshot_path),
    ]

    def invoke(_: int) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, text=True, capture_output=True, check=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        completed = list(pool.map(invoke, range(8)))
    assert {item.returncode for item in completed} == {0}, [
        item.stderr or item.stdout for item in completed if item.returncode
    ]
    assert all(json.loads(item.stdout)["profile"] == snapshot for item in completed)
    assert len(list((root / "profile-registry" / "profiles").glob("profile-*.json"))) == 1


def test_registry_rejects_symlink_entries_when_platform_allows_them(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    registered = registry.register(profile())
    target = next((tmp_path / "profiles").glob("profile-*.json"))
    link = tmp_path / "profiles" / ("profile-" + "f" * 64 + ".json")
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not available")
    assert registered.snapshot["profile_id"] == "systematic-reviewer"
    with pytest.raises(ProfileRegistryError, match="unsafe registry entry"):
        registry.list()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction coverage")
def test_registry_rejects_windows_junction_without_symlink_privilege(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    registry.register(profile())
    target = tmp_path / "outside-profile-target"
    target.mkdir()
    sentinel = target / "must-survive.txt"
    sentinel.write_text("preserve target", encoding="utf-8")
    junction = tmp_path / "profiles" / ("profile-" + "f" * 64 + ".json")
    created = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
        text=True,
        capture_output=True,
        check=False,
    )
    if created.returncode != 0:
        pytest.skip("junction creation is unavailable")
    try:
        assert not junction.is_symlink()
        with pytest.raises(ProfileRegistryError, match="unsafe registry entry"):
            registry.list()
    finally:
        if junction.exists():
            os.rmdir(junction)
    assert sentinel.read_text(encoding="utf-8") == "preserve target"


def test_list_has_no_states_filter(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path)
    registry.register(profile())
    rows = registry.list(capability="SCIENTIFIC_METHOD")
    assert rows
    assert all("qualification_state" not in item.snapshot for item in rows)


def test_list_unknown_capability_names_allowed_values(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path, ensure_dirs=False)
    with pytest.raises(ProfileRegistryError) as exc:
        registry.list(capability="RESEARCH")
    message = str(exc.value)
    for capability in (
        "DISCOVERY",
        "SOURCE_TRACE",
        "PRIMARY_DOC_ANALYSIS",
        "SCIENTIFIC_METHOD",
        "QUANTITATIVE_ANALYSIS",
        "DOMAIN_ADJUDICATION",
        "ADVERSARIAL_CHECK",
    ):
        assert capability in message
