"""Pinned agency-agents methods enter only as CANDIDATE source bundles."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from research_swarm.agency_agents_catalog import (
    EXPECTED_LICENSE_SHA256,
    EXPECTED_UPSTREAM_SHA256,
    SELECTED,
    UPSTREAM_COMMIT,
    agency_candidate_snapshots,
    build_agency_agents_candidate_catalog,
    default_agency_catalog_root,
    materialize_agency_agents_candidate_catalog,
)
from research_swarm.archive import sha256_bytes
from research_swarm.cli import main
from research_swarm.client_catalog import (
    NOT_LIVING_LIBRARY_PROFILE_IDS,
    ClientCatalog,
    ClientCatalogError,
)
from research_swarm.profiles import ProfileRegistry, inspect_candidate_bundle


REPO_ROOT = Path(__file__).resolve().parents[1]
CATALOG = default_agency_catalog_root(REPO_ROOT)
ORIGINAL_FOUR = {
    "agency-x-twitter-intelligence-analyst",
    "agency-academic-historian",
    "agency-academic-statistician",
    "agency-clinical-evidence",
}


def _copy_sources(dest: Path) -> None:
    shutil.copytree(CATALOG / "sources", dest / "sources")
    shutil.copy2(CATALOG / "inventory.v1.json", dest / "inventory.v1.json")


def test_pinned_upstream_bytes_match_audited_commit() -> None:
    license_digest = sha256_bytes((CATALOG / "sources" / "LICENSE").read_bytes())
    assert license_digest == EXPECTED_LICENSE_SHA256
    assert len(EXPECTED_UPSTREAM_SHA256) == 259
    for relative, expected in EXPECTED_UPSTREAM_SHA256.items():
        digest = sha256_bytes((CATALOG / "sources" / "upstream" / relative).read_bytes())
        assert digest == expected


def test_materialize_rebuild_is_byte_identical(tmp_path: Path) -> None:
    dest = tmp_path / "catalog"
    _copy_sources(dest)
    built = materialize_agency_agents_candidate_catalog(dest)
    committed = json.loads((CATALOG / "catalog-manifest.v1.json").read_text(encoding="utf-8"))
    assert built["manifest"]["profile_count"] == 259
    assert built["manifest"]["import_state"] == "CANDIDATE"
    assert built["manifest"]["upstream_commit"] == UPSTREAM_COMMIT
    assert ORIGINAL_FOUR <= set(built["manifest"]["profile_ids"])
    assert built["manifest"]["profile_content_sha256_list"] == committed[
        "profile_content_sha256_list"
    ]
    assert {item["qualification_state"] for item in built["profiles"]} == {"CANDIDATE"}
    assert all(
        item["qualification"]["qualification_binding"] is None
        for item in built["profiles"]
    )


def test_each_override_bundle_imports_only_as_candidate(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path / "registry")
    overrides = [spec for spec in SELECTED if spec["profile_id"] in ORIGINAL_FOUR]
    assert {spec["profile_id"] for spec in overrides} == ORIGINAL_FOUR
    for spec in overrides:
        bundle = CATALOG / "bundles" / spec["profile_id"]
        inspection = inspect_candidate_bundle(bundle)
        assert inspection["source_status"] == "CANDIDATE_SOURCE_ONLY_AFTER_REBASE"
        assert inspection["upstream_commit"] == UPSTREAM_COMMIT
        snapshot = json.loads(
            (CATALOG / "profiles" / spec["profile_id"] / "snapshot.json").read_text(
                encoding="utf-8"
            )
        )
        selected = registry.import_candidate_bundle(bundle, snapshot)
        assert selected.snapshot["qualification_state"] == "CANDIDATE"
        assert registry.select(
            spec["capability"],
            spec["domain"],
            required_tools=("WebSearch", "WebFetch", "XSearch"),
        ) is None


def test_client_catalog_lists_repo_candidates_without_invented_lanes(
    tmp_path: Path,
) -> None:
    listed = ClientCatalog(tmp_path / "archive").list_profiles()
    ids = {item["profile_id"] for item in listed["profiles"]}
    assert listed["count"] == 259
    assert ORIGINAL_FOUR <= ids
    assert "agency-finance-tax-strategist" in ids
    assert NOT_LIVING_LIBRARY_PROFILE_IDS.isdisjoint(ids)
    agency = [
        item
        for item in listed["profiles"]
        if item["profile_id"].startswith("agency-")
    ]
    assert len(agency) == 259
    assert {item["qualification_state"] for item in agency} == {"CANDIDATE"}
    loaded = agency_candidate_snapshots(CATALOG)
    assert [item["profile_id"] for item in loaded] == [item["profile_id"] for item in SELECTED]
    with pytest.raises(ClientCatalogError, match="PROFILE_NOT_FOUND"):
        ClientCatalog(tmp_path / "missing").get_profile(
            "household_finance_lifecycle_economist"
        )


def test_cli_import_candidate_bundle_stays_candidate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snapshot = CATALOG / "profiles" / "agency-academic-statistician" / "snapshot.json"
    bundle = CATALOG / "bundles" / "agency-academic-statistician"
    assert (
        main(
            [
                "--root",
                str(tmp_path / "runtime"),
                "profiles",
                "import-candidate-bundle",
                "--bundle",
                str(bundle),
                "--snapshot",
                "@" + str(snapshot),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["operation"] == "import-candidate-bundle"
    assert result["profile"]["qualification_state"] == "CANDIDATE"
    assert result["profile"]["profile_id"] == "agency-academic-statistician"


def test_build_without_write_does_not_require_committed_snapshots(tmp_path: Path) -> None:
    dest = tmp_path / "scratch"
    _copy_sources(dest)
    built = build_agency_agents_candidate_catalog(dest, write=False)
    assert not (dest / "profiles").exists()
    assert built["manifest"]["profile_count"] == 259
    assert (dest / "bundles" / SELECTED[0]["profile_id"] / "CLAUDE.md").is_file()
