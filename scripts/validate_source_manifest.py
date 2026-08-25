#!/usr/bin/env python3
"""Validate the P2.2b source/component manifest without network or inference."""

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
MANIFEST = ROOT / "manifests" / "source-component-manifest.v1.json"
OUTPUT = ROOT / "validation" / "p2-2b-validation.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")

REQUIRED_COMPONENTS = {
    "legacy-source-packets",
    "legacy-ledger-recovery",
    "legacy-runner-parser",
    "legacy-perspective-library",
    "legacy-evaluation-exit-stack",
    "legacy-policy-quarantine",
    "paw-neutral-contracts",
    "paw-canonical-hash",
    "paw-security-scan",
    "paw-schema-validator",
    "grok-build-upstream-adapter",
    "storm-method",
    "gpt-researcher-method",
    "open-deep-research-method",
    "deerflow-ops",
    "deep-research-bench-evaluation",
    "anthropic-multiagent-study",
    "mast-failure-taxonomy",
    "frontier-comparables-radar",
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
SECRET_PATTERNS = {
    "xai_key": re.compile(r"\bxai-(?!grok-)[A-Za-z0-9_-]{12,}\b"),
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    "github_token": re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{12,}\b"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_git(path: pathlib.Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return completed.stdout.strip()


def main() -> int:
    checks: dict[str, Any] = {}
    errors: list[str] = []

    try:
        raw = MANIFEST.read_bytes()
        manifest = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        report = {"ok": False, "errors": [f"manifest_load:{exc}"]}
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 1

    checks["manifest_identity"] = {
        "ok": manifest.get("manifest_version") == "source-component-manifest.v1",
        "path": str(MANIFEST),
        "sha256": digest(raw),
    }
    if not checks["manifest_identity"]["ok"]:
        errors.append("manifest_identity")

    components = manifest.get("components")
    if not isinstance(components, list):
        components = []
        errors.append("components_not_list")

    ids = [item.get("component_id") for item in components if isinstance(item, dict)]
    duplicates = sorted({item for item in ids if item and ids.count(item) > 1})
    missing = sorted(REQUIRED_COMPONENTS - set(ids))
    unexpected = sorted(set(ids) - REQUIRED_COMPONENTS)
    checks["component_inventory"] = {
        "ok": not duplicates and not missing and not unexpected and len(ids) == 19,
        "count": len(ids),
        "missing": missing,
        "unexpected": unexpected,
        "duplicates": duplicates,
    }
    if not checks["component_inventory"]["ok"]:
        errors.append("component_inventory")

    structure_failures: list[dict[str, Any]] = []
    test_ids: list[str] = []
    for item in components:
        if not isinstance(item, dict):
            structure_failures.append({"component": None, "reason": "not_object"})
            continue
        cid = item.get("component_id")
        decision = item.get("decision") if isinstance(item.get("decision"), dict) else {}
        test = (
            item.get("required_test_before_migration")
            if isinstance(item.get("required_test_before_migration"), dict)
            else {}
        )
        modes = decision.get("incorporation_modes")
        required_text = [
            item.get("mechanism"),
            decision.get("migration_status"),
            decision.get("rationale"),
            test.get("test_id"),
            test.get("description"),
            test.get("pass_criterion"),
            item.get("rollback"),
        ]
        reasons: list[str] = []
        if any(not isinstance(value, str) or not value.strip() for value in required_text):
            reasons.append("missing_required_text")
        if decision.get("disposition") not in ALLOWED_DISPOSITIONS:
            reasons.append("invalid_disposition")
        if not isinstance(modes, list) or not modes or set(modes) - ALLOWED_MODES:
            reasons.append("invalid_modes")
        if not isinstance(item.get("artifacts"), list) or not item.get("artifacts"):
            reasons.append("missing_artifacts")
        if not isinstance(item.get("limitations"), list) or not item.get("limitations"):
            reasons.append("missing_limitations")
        if not isinstance(item.get("dependencies"), list):
            reasons.append("invalid_dependencies")
        if test.get("status") != "pending":
            reasons.append("test_status_must_be_pending_in_p2_2b")
        if test.get("test_id"):
            test_ids.append(test["test_id"])
        if reasons:
            structure_failures.append({"component": cid, "reasons": reasons})
    duplicate_tests = sorted({item for item in test_ids if test_ids.count(item) > 1})
    checks["component_contract"] = {
        "ok": not structure_failures and not duplicate_tests,
        "failures": structure_failures,
        "duplicate_test_ids": duplicate_tests,
    }
    if not checks["component_contract"]["ok"]:
        errors.append("component_contract")

    roots = manifest.get("source_roots", {})
    local_roots = {
        "legacy": pathlib.Path(roots.get("legacy", {}).get("path", "")),
        "paw": pathlib.Path(roots.get("paw", {}).get("path", "")),
    }
    local_failures: list[dict[str, Any]] = []
    remote_failures: list[dict[str, Any]] = []
    artifact_count = 0
    for item in components:
        if not isinstance(item, dict):
            continue
        for artifact in item.get("artifacts", []):
            artifact_count += 1
            kind = artifact.get("kind")
            expected = artifact.get("sha256")
            if not isinstance(expected, str) or not SHA256_RE.fullmatch(expected):
                (local_failures if kind in {"local_file", "local_binary"} else remote_failures).append(
                    {"component": item.get("component_id"), "reason": "invalid_sha256", "artifact": artifact}
                )
                continue
            if kind == "local_file":
                root_id = artifact.get("root_id")
                path = local_roots.get(root_id, pathlib.Path()) / artifact.get("relative_path", "")
                if not path.is_file():
                    local_failures.append({"component": item.get("component_id"), "path": str(path), "reason": "missing"})
                    continue
                observed = digest(path.read_bytes())
                if observed != expected or path.stat().st_size != artifact.get("bytes"):
                    local_failures.append(
                        {
                            "component": item.get("component_id"),
                            "path": str(path),
                            "reason": "bytes_or_hash_changed",
                            "expected": expected,
                            "observed": observed,
                        }
                    )
            elif kind == "local_binary":
                path = pathlib.Path.home() / ".grok" / "bin" / "grok.exe"
                if not path.is_file() or digest(path.read_bytes()) != expected:
                    local_failures.append({"component": item.get("component_id"), "path": str(path), "reason": "binary_missing_or_changed"})
            elif kind == "remote_git":
                commit = artifact.get("git_commit", "")
                url = artifact.get("url", "")
                pin = digest(f"git:{url}@{commit}".encode())
                if not COMMIT_RE.fullmatch(commit) or pin != expected:
                    remote_failures.append({"component": item.get("component_id"), "url": url, "reason": "git_pin_invalid"})
            elif kind == "remote_reference":
                url = artifact.get("url", "")
                if digest(url.encode()) != expected or artifact.get("sha256_kind") != "url_locator_not_content":
                    remote_failures.append({"component": item.get("component_id"), "url": url, "reason": "reference_pin_invalid"})
            else:
                remote_failures.append({"component": item.get("component_id"), "reason": "unknown_artifact_kind", "kind": kind})
    checks["artifact_integrity"] = {
        "ok": not local_failures and not remote_failures,
        "artifact_count": artifact_count,
        "local_failures": local_failures,
        "remote_failures": remote_failures,
    }
    if not checks["artifact_integrity"]["ok"]:
        errors.append("artifact_integrity")

    paw_path = local_roots["paw"]
    expected_commit = roots.get("paw", {}).get("commit")
    try:
        observed_commit = run_git(paw_path, "rev-parse", "HEAD")
    except (subprocess.SubprocessError, OSError) as exc:
        observed_commit = f"ERROR:{exc}"
    paw_git_ok = observed_commit == expected_commit and roots.get("paw", {}).get("repository_state") == "dirty"
    checks["paw_git_pin"] = {
        "ok": paw_git_ok,
        "expected_commit": expected_commit,
        "observed_commit": observed_commit,
        "manifest_state": roots.get("paw", {}).get("repository_state"),
    }
    if not paw_git_ok:
        errors.append("paw_git_pin")

    unsafe_promotions: list[dict[str, str]] = []
    for item in components:
        if not isinstance(item, dict):
            continue
        decision = item.get("decision", {})
        status = str(decision.get("migration_status", ""))
        modes = set(decision.get("incorporation_modes", []))
        license_status = str(item.get("license_status", ""))
        if status in {"ready", "migration_ready", "implemented"}:
            unsafe_promotions.append({"component": item.get("component_id", ""), "reason": "premature_ready_status"})
        if "CODE_CANDIDATE" in modes and "unknown" in license_status and not status.startswith("blocked"):
            unsafe_promotions.append({"component": item.get("component_id", ""), "reason": "unknown_license_code_not_blocked"})
        if decision.get("disposition") in {"REPLACE", "RETIRE"} and "CODE_CANDIDATE" in modes:
            unsafe_promotions.append({"component": item.get("component_id", ""), "reason": "replaced_or_retired_code_candidate"})
    summary = manifest.get("summary", {})
    if summary.get("code_migration_ready_count") != 0:
        unsafe_promotions.append({"component": "summary", "reason": "ready_count_not_zero"})
    checks["migration_gate"] = {
        "ok": not unsafe_promotions,
        "unsafe_promotions": unsafe_promotions,
        "code_migration_ready_count": summary.get("code_migration_ready_count"),
    }
    if unsafe_promotions:
        errors.append("migration_gate")

    raw_text = raw.decode("utf-8", errors="replace")
    secret_findings = [name for name, pattern in SECRET_PATTERNS.items() if pattern.search(raw_text)]
    checks["secret_scan"] = {"ok": not secret_findings, "findings": secret_findings}
    if secret_findings:
        errors.append("secret_scan")

    report = {
        "validator": "p2-2b-source-manifest-v1",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "ok": not errors,
        "checks": checks,
        "errors": errors,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
