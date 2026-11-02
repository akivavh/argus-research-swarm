"""Supervisor failures retain evidence, native storage diagnostics and terminal state."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from research_swarm.archive import RunArchive
from research_swarm.catalog import Catalog
from research_swarm.models import StaleFencingToken
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService
from tests.test_continue_attempt_ids import _envelope, _panel_roster, _service
from tests.test_dynamic_controller import claim, proposal, source


def _start_panel(service: ResearchService) -> str:
    roster = _panel_roster(
        service.root, roster_id="issue261-panel",
        first_focus="Find the official policy and propose its distinct tables.",
        second_focus="Independently check the counterevidence.",
    )
    return service.start_research(
        {
            "question": "Which retained tables support the policy?",
            "deliverable": "A source-bound brief",
            "mode": "PANEL",
            "branch_budget": {"max_per_lens": None, "max_total": None, "max_waves": None},
        },
        idempotency_key="issue261-unbounded", roster=roster,
    )["run_id"]


def _script(*, historical_counts: bool = False):
    def response(invocation):
        bid = invocation.branch["branch_id"]
        if bid == "branch:roster:m1":
            envelope = _envelope("lead", "https://example.test/policy", "policy", "The policy has distinct tables.")
            envelope["branch_proposals"] = [
                proposal(
                    f"table-{index}", ["lead"], capability="SOURCE_TRACE",
                    objective=f"Trace the distinct official table {index}.",
                    why=f"Table {index} is independent of the other tables.",
                )
                for index in range(3)
            ]
            if historical_counts:
                envelope["sources"].extend(
                    source(
                        f"source-{index}", f"https://example.test/retained/{index}",
                        kind="material", authority="primary_repository", access_state="retrieved",
                    )
                    for index in range(177)
                )
                envelope["claims"].extend(
                    claim(f"claim-{index}", "lead", f"Retained finding {index}.", "The policy has distinct tables.")
                    for index in range(221)
                )
            return envelope
        token = bid.rsplit(":", 1)[-1]
        return _envelope(f"s-{token}", f"https://example.test/{token}", f"c-{token}", f"The {token} table is retained.")

    return response


def _checkpoint(service: ResearchService, run_id: str):
    return service.catalog.load_checkpoint(run_id, "owner", "client")


def test_unbounded_panel_executes_second_wave_and_seals_a_terminal_checkpoint(tmp_path: Path) -> None:
    provider = ScriptedProvider(_script(), resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    run_id = _start_panel(service)
    service.supervise(run_id)
    result = service.get_research(run_id)["result"]
    assert result["state"] == "COMPLETED", result.get("error")
    assert len(provider.invocations) == 5
    assert sum(item.branch["branch_id"].startswith("branch:proposal:") for item in provider.invocations) == 3
    checkpoint = _checkpoint(service, run_id)
    assert checkpoint["state"] == result["state"]
    assert checkpoint["completed_at"] == result["completed_at"]
    assert checkpoint["completed_at"]
    assert service.verify_run(run_id)["valid"] is True


@pytest.mark.parametrize(
    ("fault_point", "error_code"),
    [("event", "SQLITE_WRITE_FAILED"), ("profile", "SPECIALIST_PROFILE_ARCHIVE_FAILED")],
)
def test_readonly_write_before_second_wave_retains_179_sources_223_claims_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault_point: str, error_code: str,
) -> None:
    provider = ScriptedProvider(_script(historical_counts=True), resolved_model="grok-4.6")
    service = _service(tmp_path, provider)
    run_id = _start_panel(service)
    # The injected error is real SQLite, against a separate temporary database.
    # Its filename deliberately differs from the catalog's configured path.
    actual_db = tmp_path / "actual-readonly.sqlite"
    with sqlite3.connect(actual_db) as connection:
        connection.execute("CREATE TABLE evidence (value TEXT)")
    probe = Catalog(tmp_path / "configured-probe")
    monkeypatch.setattr(probe, "_connect", lambda: sqlite3.connect(actual_db.as_uri() + "?mode=ro", uri=True, isolation_level=None))
    original = RunArchive.append_event
    original_profile = service.catalog.archive_profile_selection
    private_value = "PRIVATE_BOUND_VALUE_MUST_NOT_APPEAR_IN_LOG"

    def fail_proposal_write(archive, event_type, payload, *args, **kwargs):
        if archive.path.name == run_id and event_type == "attempt_planned" and str(payload.get("branch_id", "")).startswith("branch:proposal:"):
            try:
                with probe._transaction() as connection:
                    connection.execute("INSERT INTO evidence (value) VALUES (?)", (private_value,))
            except sqlite3.Error as exc:
                raise RuntimeError("additional-wave write refused") from exc
        return original(archive, event_type, payload, *args, **kwargs)

    def fail_profile_write(*args, **kwargs):
        if str(args[1]).startswith("branch:proposal:"):
            with probe._transaction() as connection:
                connection.execute("INSERT INTO evidence (value) VALUES (?)", (private_value,))
        return original_profile(*args, **kwargs)

    if fault_point == "event":
        monkeypatch.setattr(RunArchive, "append_event", fail_proposal_write)
    else:
        monkeypatch.setattr(service.catalog, "archive_profile_selection", fail_profile_write)
    service.supervise(run_id)
    result = service.get_research(run_id, include_record=True)["result"]
    assert result["state"] == "FAILED"
    assert result["error"]["code"] == error_code
    assert len(provider.invocations) == 2
    assert len(result["sources"]) == 179
    assert len(result["claims"]) == 223
    checkpoint = _checkpoint(service, run_id)
    assert checkpoint["state"] == "FAILED"
    assert checkpoint["error"] == result["error"]
    assert checkpoint["completed_at"] == result["completed_at"]
    assert checkpoint["completed_at"]
    for key in ("sources", "claims", "attempts"):
        assert checkpoint[key] == result[key]
    events = [json.loads(line) for line in service.catalog.archive(run_id).events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert not any(
        event["event_type"] in {"attempt_planned", "attempt_started"}
        and str(event["payload"].get("branch_id", "")).startswith("branch:proposal:")
        for event in events
    )
    log = (service.catalog.archive(run_id).path / "runtime/supervisor.log").read_text(encoding="utf-8")
    assert "Traceback (most recent call last)" in log
    assert ("fail_proposal_write" if fault_point == "event" else "fail_profile_write") in log
    assert "INSERT INTO evidence" in log
    assert str(actual_db) in log
    assert "sqlite_errorcode=8" in log and "sqlite_errorname=SQLITE_READONLY" in log
    assert "operation=" in log
    assert private_value not in log
    assert service.verify_run(run_id)["valid"] is True


def test_terminal_checkpoint_requires_current_fencing_token_before_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_execute(*args, **kwargs):
        raise RuntimeError("controller failed before its final checkpoint")

    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None,
        controller_factory=lambda *_: SimpleNamespace(execute=fail_execute),
    )
    run_id = _start_panel(service)
    original = service.catalog.save_controller_checkpoint

    def take_lease_before_terminal_write(run_id, checkpoint, *args, **kwargs):
        if checkpoint["state"] == "FAILED":
            with service.catalog._transaction() as connection:
                connection.execute("UPDATE runs SET fencing_token=fencing_token+1 WHERE run_id=?", (run_id,))
        return original(run_id, checkpoint, *args, **kwargs)

    monkeypatch.setattr(service.catalog, "save_controller_checkpoint", take_lease_before_terminal_write)
    with pytest.raises(StaleFencingToken):
        service.supervise(run_id)
    archive = service.catalog.archive(run_id)
    assert archive.sealed is False
    assert not (archive.path / "final/controller-result.v1.json").exists()
    assert service.catalog.get_run(run_id, "owner", "client").state == "RUNNING"
