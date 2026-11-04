from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import research_swarm.catalog as catalog_module
from tests.roster_fixtures import minimal_qualified_roster
from research_swarm.catalog import Catalog
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService


class _InjectedProcessDeath(BaseException):
    """Escape supervisor exception handling like a killed process would."""


def _empty_output() -> dict[str, Any]:
    return {
        "summary": "The bounded fixture has no useful expansion.",
        "sources": [],
        "claims": [
            {
                "claim_id": "fixture-finding",
                "parent_claim_id": None,
                "text": "The bounded fixture records one finding so the member merges.",
                "claim_type": "material",
                "source_id": None,
                "relation": "supports",
                "quote": None,
                "locator": None,
                "temporal_state": "current_snapshot",
                "exact_gap": "Exact retained support is missing.",
                "actionable_gap": False,
                "source_says": None,
                "evidence_supports": None,
                "semantic_rationale": "Fixture explicitly adjudicates the quoted proposition.",
                "limitation_scope": None,
            }
        ],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "No novel useful next action remains.",
    }


@pytest.mark.parametrize(
    ("crash_status", "ahead_event"),
    [("PLANNED", "attempt_planned"), ("RUNNING", "attempt_started")],
)
def test_service_replays_journal_ahead_of_checkpoint_without_duplicate_event_or_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_status: str,
    ahead_event: str,
) -> None:
    catalog = Catalog(tmp_path)
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        idempotency_key=f"journal-ahead-{crash_status}",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    original_atomic_write = catalog_module.atomic_write
    injected = False

    def die_before_checkpoint_replace(path: Path, content: bytes) -> None:
        nonlocal injected
        if not injected and path.name == "checkpoint.v1.json":
            envelope = json.loads(content)
            attempts = envelope.get("checkpoint", {}).get("attempts", [])
            if attempts and attempts[0].get("status") == crash_status:
                injected = True
                raise _InjectedProcessDeath("journal fsync preceded checkpoint replace")
        original_atomic_write(path, content)

    with monkeypatch.context() as fault:
        fault.setattr(catalog_module, "atomic_write", die_before_checkpoint_replace)
        with pytest.raises(_InjectedProcessDeath):
            service.supervise(run_id)

    assert injected is True
    assert provider.invocations == []
    events_before = [
        json.loads(line)
        for line in catalog.archive(run_id).events_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    ahead = [event for event in events_before if event["event_type"] == ahead_event]
    assert len(ahead) == 1
    planned = next(
        event for event in events_before if event["event_type"] == "attempt_planned"
    )
    stable_attempt_id = planned["payload"]["attempt_id"]
    stable_session_id = planned["payload"]["session_id"]

    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run_id,),
        )
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    recovered.supervise(run_id)

    assert recovered.get_research(run_id)["state"] == "COMPLETED"
    assert len(provider.invocations) == 1
    assert provider.invocations[0].attempt_id == stable_attempt_id
    assert provider.invocations[0].session_id == stable_session_id
    events_after = [
        json.loads(line)
        for line in catalog.archive(run_id).events_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    assert sum(event["event_type"] == "attempt_planned" for event in events_after) == 1
    assert sum(event["event_type"] == "attempt_started" for event in events_after) == 1
    # route_decided is also journal-ahead in the PLANNED fault and carries a
    # regenerated occurred_at inside its payload; semantic normalization must
    # replay the original event rather than append a timestamp-only duplicate.
    assert sum(event["event_type"] == "route_decided" for event in events_after) == 1
    assert len({event["event_id"] for event in events_after}) == len(events_after)
    assert catalog.archive(run_id).verify_event_chain() == ()
    attempts = catalog.list_attempts(run_id, "owner", "codex")
    assert len(attempts) == 1
    assert attempts[0].attempt_id == stable_attempt_id
    assert attempts[0].session_id == stable_session_id


def test_service_recovers_postretrieval_torn_checkpoint_without_provider_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file-ahead/SQLite-behind checkpoint replays staged bytes, not Grok."""

    catalog = Catalog(tmp_path)
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        idempotency_key="postretrieval-torn-checkpoint",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    original_atomic_write = catalog_module.atomic_write
    injected = False

    def die_after_completed_checkpoint(path: Path, content: bytes) -> None:
        nonlocal injected
        original_atomic_write(path, content)
        if injected or path.name != "checkpoint.v1.json":
            return
        envelope = json.loads(content)
        checkpoint = envelope.get("checkpoint", {})
        attempts = checkpoint.get("attempts", [])
        if attempts and attempts[0].get("status") == "COMPLETED" and checkpoint.get(
            "staged_results"
        ):
            injected = True
            raise _InjectedProcessDeath("after checkpoint replace, before SQLite commit")

    with monkeypatch.context() as fault:
        fault.setattr(catalog_module, "atomic_write", die_after_completed_checkpoint)
        with pytest.raises(_InjectedProcessDeath):
            service.supervise(run_id)

    assert injected is True
    assert len(provider.invocations) == 1
    archived = catalog.load_checkpoint(run_id, "owner", "cursor")
    assert archived is not None
    assert archived["attempts"][0]["status"] == "COMPLETED"
    assert archived["staged_results"]
    # The uncommitted SQL transition rolled back, exactly modelling the torn
    # boundary where the reconstructible archive is one state ahead.
    persisted_before = catalog.list_attempts(run_id, "owner", "cursor")
    assert len(persisted_before) == 1
    assert str(persisted_before[0].status) == "RUNNING"
    stable_attempt_id = archived["attempts"][0]["attempt_id"]
    stable_session_id = archived["attempts"][0]["session_id"]

    # Model process death by expiring its unreleased lease; the next supervisor
    # receives a new fencing token and reconciles from archive bytes.
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run_id,),
        )
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    recovered.supervise(run_id)

    terminal = recovered.get_research(run_id)
    assert terminal["state"] == "COMPLETED", terminal.get("result")
    assert len(provider.invocations) == 1
    attempts = catalog.list_attempts(run_id, "owner", "codex")
    assert len(attempts) == 1
    assert attempts[0].attempt_id == stable_attempt_id
    assert attempts[0].session_id == stable_session_id
    assert str(attempts[0].status) == "COMPLETED"
    assert catalog.verify_run(run_id, "owner", "codex").valid

    # SQLite is operational only: the sealed filesystem checkpoint must rebuild
    # the exact physical attempt/session identity without provider access.
    for suffix in ("", "-wal", "-shm"):
        database = Path(str(tmp_path / "catalog.sqlite") + suffix)
        if database.exists():
            database.unlink()
    rebuilt = Catalog.rebuild_from_archives(tmp_path)
    rebuilt_attempts = rebuilt.list_attempts(run_id, "owner", "codex")
    assert len(rebuilt_attempts) == 1
    assert rebuilt_attempts[0].attempt_id == stable_attempt_id
    assert rebuilt_attempts[0].session_id == stable_session_id
    assert rebuilt.verify_run(run_id, "owner", "codex").valid


def test_service_never_reinvokes_when_retrieval_preceded_failed_checkpoint_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without staged bytes, a reconciled RUNNING call blocks rather than repeats."""

    catalog = Catalog(tmp_path)
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    run_id = service.start_research(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        idempotency_key="retrieved-before-checkpoint-replace",
        roster=minimal_qualified_roster(),
    )["run_id"]
    original_atomic_write = catalog_module.atomic_write
    injected = False

    def die_before_staged_checkpoint(path: Path, content: bytes) -> None:
        nonlocal injected
        if not injected and path.name == "checkpoint.v1.json":
            checkpoint = json.loads(content).get("checkpoint", {})
            attempts = checkpoint.get("attempts", [])
            if attempts and attempts[0].get("status") == "COMPLETED" and checkpoint.get(
                "staged_results"
            ):
                injected = True
                raise _InjectedProcessDeath("retrieval exists but staged checkpoint does not")
        original_atomic_write(path, content)

    with monkeypatch.context() as fault:
        fault.setattr(catalog_module, "atomic_write", die_before_staged_checkpoint)
        with pytest.raises(_InjectedProcessDeath):
            service.supervise(run_id)

    assert injected is True
    assert len(provider.invocations) == 1
    checkpoint = catalog.load_checkpoint(run_id, "owner", "cursor")
    assert checkpoint is not None
    assert checkpoint["attempts"][0]["status"] == "RUNNING"
    assert not checkpoint["staged_results"]

    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run_id,),
        )
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    recovered.supervise(run_id)

    terminal = recovered.get_research(run_id)
    assert terminal["state"] == "BLOCKED", terminal.get("result")
    assert terminal["result"]["error"]["code"] == "AMBIGUOUS_PROVIDER_ATTEMPT"
    assert len(provider.invocations) == 1
    attempts = catalog.list_attempts(run_id, "owner", "codex")
    assert len(attempts) == 1
    assert str(attempts[0].status) == "AMBIGUOUS"
    assert catalog.verify_run(run_id, "owner", "codex").valid
    events = [
        json.loads(line)
        for line in catalog.archive(run_id).events_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    assert len({event["event_id"] for event in events}) == len(events)


def test_atomic_write_replaces_checkpoint_while_a_reader_holds_it(
    tmp_path: Path,
) -> None:
    """Windows denies os.replace if another handle still has the dest open.

    MCP get_research polls checkpoint.v1.json while the supervisor writes it.
    WinError 5 there is SUPERVISOR_FAILED and flakes the stdio reconnect test.
    """

    import threading
    import time

    from research_swarm.archive import atomic_write

    dest = tmp_path / "runtime" / "checkpoint.v1.json"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b'{"old":true}')
    holder = dest.open("rb")

    def release() -> None:
        time.sleep(0.2)
        holder.close()

    threading.Thread(target=release, daemon=True).start()
    atomic_write(dest, b'{"new":true}')
    assert dest.read_bytes() == b'{"new":true}'
