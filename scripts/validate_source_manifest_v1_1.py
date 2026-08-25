#!/usr/bin/env python3
"""Validate the corrected P2.2b source/component provenance freeze offline."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifests" / "source-component-manifest.v1.1.json"
AUDIT = ROOT / "validation" / "source-remote-content-audit.v1.json"
OUTPUT = ROOT / "validation" / "p2-2b-validation.v1.1.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

REQUIRED_COMPONENTS = {
    "legacy-source-packets",
    "legacy-ledger-recovery",
    "legacy-runner-parser",
    "legacy-policy-quarantine",
    "legacy-evaluation-exit-stack",
    "legacy-perspective-library",
    "legacy-mcp-readonly",
    "paw-neutral-contracts",
    "paw-canonical-hash",
    "paw-security-scan",
    "paw-schema-validator",
    "paw-full-runtime",
    "paw-bio-project-pack",
    "paw-rebaseline-decisions",
    "grok-native-runtime",
    "grok-public-source-mirror",
    "storm-method",
    "gpt-researcher-method",
    "open-deep-research-method",
    "deerflow-ops",
    "deep-research-bench-evaluation",
    "deep-research-bench-ii-evaluation",
    "anthropic-multiagent-study",
    "mast-failure-taxonomy",
    "scaling-agent-systems-study",
    "frontier-comparables-radar",
    "agent-framework-comparables-radar",
}
ALLOWED_DISPOSITIONS = {"KEEP", "ADAPT", "REPLACE", "RETIRE", "RADAR"}
ALLOWED_MODES = {
    "METHOD",
    "METHOD_OPS",
    "CONTRACT",
    "CODE_CANDIDATE",
    "UPSTREAM_ADAPTER",
    "EVALUATION",
    "BENCHMARK_ONLY",
    "NO_IMPORT",
}
ALLOWED_KINDS = {"local_file", "local_binary", "remote_immutable", "remote_volatile"}
SECRET_PATTERNS = {
    "xai_key": re.compile(r"\bxai-(?!grok-)[A-Za-z0-9_-]{12,}\b"),
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    "github_token": re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{12,}\b"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: pathlib.Path) -> str:
    return digest(path.read_bytes())


def load_json(path: pathlib.Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value, raw


def run_git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def normalized_git_status(repo: pathlib.Path, path: pathlib.Path) -> str:
    relative = path.relative_to(repo).as_posix()
    status = run_git(repo, "status", "--porcelain", "--untracked-files=all", "--", relative)
    if not status:
        return "clean"
    if status.startswith("??"):
        return "untracked"
    if "D" in status[:2]:
        return "deleted"
    return "modified"


def audit_index(audit: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for repository in audit.get("repositories", []):
        candidates = [repository.get("readme", {})]
        candidates.extend(repository.get("license_artifacts", []))
        candidates.extend(repository.get("additional_artifacts", []))
        for item in candidates:
            url = item.get("immutable_url")
            if url:
                rows[url] = item
    for section in ("references", "reference_variants"):
        for item in audit.get(section, []):
            url = item.get("url")
            if url:
                rows[url] = item
    return rows


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    try:
        manifest, manifest_raw = load_json(MANIFEST)
        audit, audit_raw = load_json(AUDIT)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        report = {"ok": False, "errors": [f"load:{exc}"]}
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report))
        return 1

    identity_ok = manifest.get("manifest_version") == "source-component-manifest.v1.1"
    checks["manifest_identity"] = {
        "ok": identity_ok,
        "path": MANIFEST.relative_to(ROOT).as_posix(),
        "sha256": digest(manifest_raw),
    }
    if not identity_ok:
        errors.append("manifest_identity")

    supersedes = manifest.get("supersedes", {})
    old_path = ROOT / str(supersedes.get("path", ""))
    supersedes_ok = (
        old_path.is_file()
        and SHA256_RE.fullmatch(str(supersedes.get("sha256", ""))) is not None
        and file_digest(old_path) == supersedes.get("sha256")
    )
    checks["supersession_pin"] = {"ok": supersedes_ok, "path": str(old_path)}
    if not supersedes_ok:
        errors.append("supersession_pin")

    audit_ref = manifest.get("remote_content_audit", {})
    audit_ok = (
        audit_ref.get("path") == AUDIT.relative_to(ROOT).as_posix()
        and audit_ref.get("sha256") == digest(audit_raw)
        and audit.get("summary", {}).get("errors") == []
    )
    checks["remote_audit_pin"] = {
        "ok": audit_ok,
        "path": AUDIT.relative_to(ROOT).as_posix(),
        "sha256": digest(audit_raw),
    }
    if not audit_ok:
        errors.append("remote_audit_pin")

    components = manifest.get("components", [])
    component_ids = [item.get("component_id") for item in components if isinstance(item, dict)]
    missing_components = sorted(REQUIRED_COMPONENTS - set(component_ids))
    duplicate_components = sorted({item for item in component_ids if item and component_ids.count(item) > 1})
    inventory_ok = not missing_components and not duplicate_components
    checks["component_inventory"] = {
        "ok": inventory_ok,
        "count": len(component_ids),
        "required_count": len(REQUIRED_COMPONENTS),
        "missing": missing_components,
        "duplicates": duplicate_components,
        "extensions": sorted(set(component_ids) - REQUIRED_COMPONENTS),
    }
    if not inventory_ok:
        errors.append("component_inventory")

    remote_rows = audit_index(audit)
    paw_root = pathlib.Path(manifest.get("source_roots", {}).get("paw", {}).get("path", ""))
    source_ids: list[str] = []
    artifact_failures: list[dict[str, Any]] = []
    component_failures: list[dict[str, Any]] = []
    local_count = 0
    remote_count = 0
    locator_as_content = 0

    for component in components:
        if not isinstance(component, dict):
            component_failures.append({"component": None, "reason": "not_object"})
            continue
        cid = component.get("component_id")
        decision = component.get("decision", {})
        test = component.get("required_test_before_migration", {})
        modes = decision.get("incorporation_modes", [])
        required_text = [
            component.get("mechanism"),
            decision.get("migration_status"),
            decision.get("rationale"),
            test.get("test_id"),
            test.get("description"),
            test.get("pass_criterion"),
            component.get("rollback"),
        ]
        reasons: list[str] = []
        if any(not isinstance(value, str) or not value.strip() for value in required_text):
            reasons.append("missing_required_text")
        if decision.get("disposition") not in ALLOWED_DISPOSITIONS:
            reasons.append("invalid_disposition")
        if not isinstance(modes, list) or not modes or set(modes) - ALLOWED_MODES:
            reasons.append("invalid_modes")
        if not isinstance(component.get("dependencies"), list):
            reasons.append("invalid_dependencies")
        if not isinstance(component.get("limitations"), list) or not component.get("limitations"):
            reasons.append("missing_limitations")
        artifacts = component.get("artifacts", [])
        if not isinstance(artifacts, list) or not artifacts:
            reasons.append("missing_artifacts")
        if test.get("status") not in {"pending", "passed"}:
            reasons.append("invalid_test_status")
        if reasons:
            component_failures.append({"component": cid, "reasons": reasons})

        for artifact in artifacts if isinstance(artifacts, list) else []:
            sid = artifact.get("source_id")
            source_ids.append(sid)
            failures: list[str] = []
            kind = artifact.get("kind")
            expected_hash = str(artifact.get("sha256", ""))
            if not isinstance(sid, str) or not sid.strip():
                failures.append("missing_source_id")
            if kind not in ALLOWED_KINDS:
                failures.append("invalid_kind")
            if not artifact.get("logical_path"):
                failures.append("missing_logical_path")
            if SHA256_RE.fullmatch(expected_hash) is None:
                failures.append("invalid_sha256")
            for field in ("type", "authority"):
                if not isinstance(artifact.get(field), str) or not artifact.get(field):
                    failures.append(f"missing_{field}")
            if not isinstance(artifact.get("git"), dict):
                failures.append("missing_git")
            license_info = artifact.get("license")
            if not isinstance(license_info, dict) or not isinstance(license_info.get("status"), str):
                failures.append("missing_license_contract")

            if kind in {"local_file", "local_binary"}:
                local_count += 1
                path = pathlib.Path(str(artifact.get("absolute_path", "")))
                if artifact.get("sha256_kind") != "file_bytes":
                    failures.append("local_sha256_kind")
                if not path.is_file():
                    failures.append("local_missing")
                else:
                    if file_digest(path) != expected_hash:
                        failures.append("local_hash_drift")
                    if path.stat().st_size != artifact.get("bytes"):
                        failures.append("local_size_drift")
                    try:
                        path.relative_to(paw_root)
                    except (ValueError, TypeError):
                        pass
                    else:
                        expected_status = artifact.get("git", {}).get("file_status")
                        observed_status = normalized_git_status(paw_root, path)
                        if expected_status != observed_status:
                            failures.append(f"paw_status_drift:{expected_status}->{observed_status}")
            elif kind in {"remote_immutable", "remote_volatile"}:
                remote_count += 1
                url = artifact.get("immutable_url") or artifact.get("url")
                locator_hash = str(artifact.get("locator_sha256", ""))
                if artifact.get("sha256_kind") != "http_body_bytes":
                    failures.append("remote_sha256_kind")
                if not isinstance(url, str) or not url:
                    failures.append("remote_url_missing")
                elif digest(url.encode("utf-8")) != locator_hash:
                    failures.append("locator_hash_invalid")
                if expected_hash == locator_hash:
                    failures.append("locator_used_as_content")
                    locator_as_content += 1
                audited = remote_rows.get(str(url))
                if not audited:
                    failures.append("remote_not_in_direct_get_audit")
                else:
                    if audited.get("sha256") != expected_hash:
                        failures.append("remote_audit_hash_mismatch")
                    if audited.get("bytes") != artifact.get("bytes"):
                        failures.append("remote_audit_size_mismatch")
                if kind == "remote_volatile" and artifact.get("volatile") is not True:
                    failures.append("volatile_flag_missing")
                if kind == "remote_immutable" and artifact.get("volatile") is True:
                    failures.append("immutable_marked_volatile")

            if isinstance(license_info, dict) and license_info.get("status") == "verified_primary":
                evidence_url = license_info.get("evidence_path_or_url")
                evidence_hash = license_info.get("evidence_sha256")
                audited_license = remote_rows.get(str(evidence_url))
                if not evidence_url or SHA256_RE.fullmatch(str(evidence_hash or "")) is None:
                    failures.append("verified_license_missing_evidence")
                elif not audited_license or audited_license.get("sha256") != evidence_hash:
                    failures.append("verified_license_not_in_audit")

            if failures:
                artifact_failures.append({"component": cid, "source_id": sid, "failures": failures})

    duplicate_sources = sorted({item for item in source_ids if item and source_ids.count(item) > 1})
    if duplicate_sources:
        artifact_failures.append({"component": None, "source_id": None, "failures": [f"duplicate_source_ids:{duplicate_sources}"]})
    checks["component_contract"] = {"ok": not component_failures, "failures": component_failures}
    checks["artifact_integrity"] = {
        "ok": not artifact_failures,
        "artifact_count": len(source_ids),
        "local_count": local_count,
        "remote_count": remote_count,
        "locator_as_content_count": locator_as_content,
        "failures": artifact_failures,
    }
    if component_failures:
        errors.append("component_contract")
    if artifact_failures:
        errors.append("artifact_integrity")

    summary = manifest.get("summary", {})
    dispositions = {
        name: sum(1 for component in components if component.get("decision", {}).get("disposition") == name)
        for name in sorted(ALLOWED_DISPOSITIONS)
    }
    summary_ok = (
        summary.get("component_count") == len(components)
        and summary.get("artifact_count") == len(source_ids)
        and summary.get("local_artifact_count") == local_count
        and summary.get("remote_content_artifact_count") == remote_count
        and summary.get("remote_locator_hash_as_content_count") == 0
        and summary.get("code_migration_ready_count") == 0
        and summary.get("disposition_counts") == dispositions
    )
    checks["summary_recalculation"] = {
        "ok": summary_ok,
        "calculated": {
            "component_count": len(components),
            "artifact_count": len(source_ids),
            "local_artifact_count": local_count,
            "remote_content_artifact_count": remote_count,
            "disposition_counts": dispositions,
        },
    }
    if not summary_ok:
        errors.append("summary_recalculation")

    try:
        paw_head = run_git(paw_root, "rev-parse", "HEAD")
        paw_dirty = bool(run_git(paw_root, "status", "--porcelain", "--untracked-files=all"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        paw_head = f"ERROR:{exc}"
        paw_dirty = False
    paw_spec = manifest.get("source_roots", {}).get("paw", {})
    paw_ok = paw_head == paw_spec.get("commit") and paw_dirty and paw_spec.get("repository_state") == "dirty"
    checks["paw_git_pin"] = {"ok": paw_ok, "expected_head": paw_spec.get("commit"), "observed_head": paw_head, "dirty": paw_dirty}
    if not paw_ok:
        errors.append("paw_git_pin")

    license_absence: dict[str, Any] = {}
    for root_id in ("legacy", "paw"):
        root_path = pathlib.Path(manifest.get("source_roots", {}).get(root_id, {}).get("path", ""))
        present = [name for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "NOTICE") if (root_path / name).is_file()]
        license_absence[root_id] = {"ok": not present, "present": present}
        if present:
            errors.append(f"{root_id}_license_state_changed")
    checks["local_license_absence"] = license_absence

    unsafe: list[dict[str, str]] = []
    for component in components:
        decision = component.get("decision", {})
        status = str(decision.get("migration_status", ""))
        modes = set(decision.get("incorporation_modes", []))
        license_status = str(component.get("license_status", ""))
        if status in {"ready", "migration_ready", "implemented"}:
            unsafe.append({"component": component.get("component_id", ""), "reason": "premature_ready"})
        if "CODE_CANDIDATE" in modes and "unknown" in license_status and not (status.startswith("blocked") or status in {"reference_only", "no_import"}):
            unsafe.append({"component": component.get("component_id", ""), "reason": "unknown_license_code_not_blocked"})
        if decision.get("disposition") in {"REPLACE", "RETIRE"} and "CODE_CANDIDATE" in modes:
            unsafe.append({"component": component.get("component_id", ""), "reason": "retired_code_candidate"})
    checks["migration_gate"] = {"ok": not unsafe, "unsafe_promotions": unsafe}
    if unsafe:
        errors.append("migration_gate")

    by_id = {component.get("component_id"): component for component in components}
    runtime_kinds = {item.get("kind") for item in by_id.get("grok-native-runtime", {}).get("artifacts", [])}
    mirror_kinds = {item.get("kind") for item in by_id.get("grok-public-source-mirror", {}).get("artifacts", [])}
    split_ok = runtime_kinds == {"local_binary"} and mirror_kinds == {"remote_immutable"}
    checks["grok_binary_source_separation"] = {"ok": split_ok, "runtime_kinds": sorted(runtime_kinds), "mirror_kinds": sorted(mirror_kinds)}
    if not split_ok:
        errors.append("grok_binary_source_separation")

    raw_text = manifest_raw.decode("utf-8", errors="replace") + audit_raw.decode("utf-8", errors="replace")
    secret_hits = [name for name, pattern in SECRET_PATTERNS.items() if pattern.search(raw_text)]
    checks["secret_scan"] = {"ok": not secret_hits, "findings": secret_hits}
    if secret_hits:
        errors.append("secret_scan")

    report = {
        "validator": "p2-2b-source-manifest-v1.1",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": report["ok"],
        "components": len(components),
        "artifacts": len(source_ids),
        "local": local_count,
        "remote_content": remote_count,
        "locator_as_content": locator_as_content,
        "errors": errors,
    }, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
