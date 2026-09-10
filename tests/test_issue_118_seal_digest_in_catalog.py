"""The catalog row must hold the trusted seal digest for a sealed run.

Without it, an editor who rewrites a retained file and recomputes the seal
manifest produces a self-consistent archive that ``verify_run`` accepts.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from research_swarm.catalog import Catalog


def request(**overrides):
    value = {
        "schema_version": "research-request.v1",
        "question": "What does the primary documentation establish?",
        "deliverable": "A cited report with explicit gaps.",
    }
    value.update(overrides)
    return value


def _sealed_run(root: Path) -> tuple[Catalog, str]:
    catalog = Catalog(root)
    run = catalog.start_run(request(), "owner", "client", "seal-digest-key")
    catalog.add_artifact(
        run.run_id,
        "retained-source",
        b"original retained bytes",
        "text/plain",
        relative_path="sources/canonical/source-1.txt",
    )
    catalog.complete_run(run.run_id, {"state": "COMPLETED"})
    return catalog, run.run_id


def _set_result_seal(store: Path, run_id: str, seal: object) -> None:
    """Plant ``result_json.seal`` the way a native finalize writes it."""

    with sqlite3.connect(store / "catalog.sqlite") as connection:
        raw = connection.execute(
            "SELECT result_json FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()[0]
        result = json.loads(raw) if raw else {}
        result["seal"] = seal
        connection.execute(
            "UPDATE runs SET result_json=? WHERE run_id=?",
            (json.dumps(result), run_id),
        )


def _clear_catalog_digest(store: Path, run_id: str) -> None:
    with sqlite3.connect(store / "catalog.sqlite") as connection:
        connection.execute(
            "UPDATE runs SET seal_sha256=NULL,seal_engine_json=NULL WHERE run_id=?",
            (run_id,),
        )


def _recompute_manifest_after_tamper(catalog: Catalog, run_id: str) -> None:
    """Rewrite one retained file and re-derive a self-consistent seal manifest."""

    archive = catalog.archive(run_id)
    retained = archive.path / "sources" / "canonical" / "source-1.txt"
    retained.write_bytes(b"rewritten retained bytes")
    archive.seal_path.unlink()
    archive.seal()


def test_recomputed_seal_manifest_after_tamper_is_rejected(tmp_path):
    catalog, run_id = _sealed_run(tmp_path / "store")
    assert catalog.verify_run(run_id).valid

    _recompute_manifest_after_tamper(catalog, run_id)

    verification = catalog.verify_run(run_id)
    assert verification.valid is False
    assert any("SEAL_DIGEST_MISMATCH" in error for error in verification.errors)
    assert verification.seal_digest_state == "MISMATCH"


def test_sealing_records_the_manifest_digest_and_engine_identity(tmp_path):
    catalog, run_id = _sealed_run(tmp_path / "store")

    record = catalog.get_run(run_id, "owner", "client")
    seal = json.loads(catalog.archive(run_id).seal_path.read_text(encoding="utf-8"))
    assert record.seal_sha256 == seal["seal_sha256"]
    assert record.seal_engine is not None
    assert set(record.seal_engine) == {
        "distribution_tree_sha256",
        "package_version",
        "source",
        "commit",
        "branch",
        "dirty",
    }

    verification = catalog.verify_run(run_id)
    assert verification.valid is True
    assert verification.seal_digest_state == "MATCHED"


def test_legacy_row_without_a_recorded_digest_stays_verifiable(tmp_path):
    """The owner's existing runs predate the column; absence is not a mismatch."""

    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    with sqlite3.connect(store / "catalog.sqlite") as connection:
        connection.execute(
            "UPDATE runs SET seal_sha256=NULL,seal_engine_json=NULL WHERE run_id=?",
            (run_id,),
        )

    verification = Catalog(store).verify_run(run_id)
    assert verification.valid is True
    assert verification.errors == ()
    assert verification.seal_digest_state == "UNRECORDED_LEGACY"


def test_catalog_opens_a_database_created_before_the_seal_digest_columns(tmp_path):
    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    with sqlite3.connect(store / "catalog.sqlite") as connection:
        connection.execute("ALTER TABLE runs DROP COLUMN seal_sha256")
        connection.execute("ALTER TABLE runs DROP COLUMN seal_engine_json")

    migrated = Catalog(store)
    with sqlite3.connect(store / "catalog.sqlite") as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(runs)")
        }
    assert {"seal_sha256", "seal_engine_json"} <= columns

    record = migrated.get_run(run_id, "owner", "client")
    assert record.seal_sha256 is None
    assert migrated.verify_run(run_id).valid is True
    assert migrated.verify_run(run_id).seal_digest_state == "UNRECORDED_LEGACY"


def test_rebuilt_index_has_no_digest_to_compare_against(tmp_path):
    """A rebuild can only read the archive it is meant to check, so it records none."""

    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    assert catalog.verify_run(run_id).seal_digest_state == "MATCHED"
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(store / "catalog.sqlite") + suffix)
        if path.exists():
            path.unlink()

    verification = Catalog.rebuild_from_archives(store).verify_run(run_id)
    assert verification.valid is True
    assert verification.seal_digest_state == "UNRECORDED_LEGACY"


def test_legacy_result_digest_matches_when_column_is_empty(tmp_path):
    """Native finalize already stored the digest on result_json.seal."""

    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    digest = catalog.get_run(run_id).seal_sha256
    assert digest

    _set_result_seal(store, run_id, {"seal_sha256": digest})
    _clear_catalog_digest(store, run_id)

    record = Catalog(store).get_run(run_id)
    assert record.seal_sha256 is None
    verification = Catalog(store).verify_run(run_id)
    assert verification.valid is True
    assert verification.errors == ()
    assert verification.seal_digest_state == "MATCHED"


def test_legacy_result_digest_mismatch_is_rejected(tmp_path):
    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    digest = catalog.get_run(run_id).seal_sha256
    wrong = "0" * 64
    assert digest and digest != wrong

    _set_result_seal(store, run_id, {"seal_sha256": wrong})
    _clear_catalog_digest(store, run_id)

    verification = Catalog(store).verify_run(run_id)
    assert verification.valid is False
    assert any("SEAL_DIGEST_MISMATCH" in error for error in verification.errors)
    assert verification.seal_digest_state == "MISMATCH"


def test_catalog_column_digest_takes_precedence_over_result_json(tmp_path):
    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    recorded = catalog.get_run(run_id).seal_sha256
    wrong = "0" * 64
    assert recorded and recorded != wrong

    _set_result_seal(store, run_id, {"seal_sha256": wrong})
    verification = Catalog(store).verify_run(run_id)
    assert verification.valid is True
    assert verification.seal_digest_state == "MATCHED"

    with sqlite3.connect(store / "catalog.sqlite") as connection:
        connection.execute(
            "UPDATE runs SET seal_sha256=? WHERE run_id=?",
            (wrong, run_id),
        )
    _set_result_seal(store, run_id, {"seal_sha256": recorded})
    verification = Catalog(store).verify_run(run_id)
    assert verification.valid is False
    assert verification.seal_digest_state == "MISMATCH"


def test_malformed_result_seal_is_ignored_when_column_is_empty(tmp_path):
    store = tmp_path / "store"
    catalog, run_id = _sealed_run(store)
    assert catalog.get_run(run_id).seal_sha256

    for seal in (
        "not-a-mapping",
        ["seal_sha256"],
        {"seal_sha256": 12},
        {"seal_sha256": ""},
        {"other": "field"},
    ):
        _set_result_seal(store, run_id, seal)
        _clear_catalog_digest(store, run_id)
        verification = Catalog(store).verify_run(run_id)
        assert verification.valid is True
        assert verification.seal_digest_state == "UNRECORDED_LEGACY"
