"""Issue #120: sealed campaign policy, unique cells, atomic reservations."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from research_swarm.campaign_policy import (
    CAMPAIGN_CELL_SLOT_USED,
    CAMPAIGN_POLICY_MISMATCH,
    CAMPAIGN_RUN_CAP_EXHAUSTED,
    CAMPAIGN_SESSION_CAP_EXHAUSTED,
    CAMPAIGN_WALL_EXCEEDED,
    CampaignReservationError,
    campaign_policy_digest,
    normalize_campaign,
)
from research_swarm.catalog import Catalog
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError


def _reserve_worker(payload: dict[str, Any]) -> str:
    """Child process: one SQLite connection competing for a campaign cell."""

    catalog = Catalog(payload["root"])
    try:
        catalog.reserve_campaign_start(
            owner_id=payload["owner_id"],
            client_id=payload["client_id"],
            campaign=payload["campaign"],
            member_count=payload["member_count"],
            estimated_tokens=payload["estimated_tokens"],
            idempotency_key=payload["idempotency_key"],
        )
    except CampaignReservationError as exc:
        return exc.code
    return "OK"


def _policy(**overrides: Any) -> dict[str, Any]:
    value = {
        "max_runs": 8,
        "max_members_per_run": 16,
        "max_physical_sessions": 24,
        "max_wall_s": 3600,
        "max_total_tokens": 50_000_000,
    }
    value.update(overrides)
    return value


def _campaign(policy: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    body = policy if policy is not None else _policy()
    value = {
        "id": "cmp_example",
        "cell_slot": "cell-03",
        "policy": body,
        "policy_digest": campaign_policy_digest(body),
    }
    value.update(overrides)
    return value


def test_campaign_requires_digest_matching_policy() -> None:
    with pytest.raises(IntakeError) as raised:
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "campaign": _campaign(policy_digest="0" * 64),
            }
        )
    assert raised.value.code in {CAMPAIGN_POLICY_MISMATCH, "INVALID_RESEARCH_REQUEST"}
    assert "policy_digest" in str(raised.value)


def test_campaign_rejects_null_cell_slot() -> None:
    with pytest.raises(IntakeError, match="cell_slot"):
        normalize_campaign(
            {
                "id": "cmp_example",
                "cell_slot": None,
                "policy": _policy(),
            }
        )


def test_campaign_seals_on_research_request() -> None:
    policy = _policy()
    sealed = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "campaign": _campaign(policy),
        }
    )
    assert sealed.campaign is not None
    assert sealed.campaign["id"] == "cmp_example"
    assert sealed.campaign["cell_slot"] == "cell-03"
    assert sealed.campaign["policy"] == policy
    assert sealed.campaign["policy_digest"] == campaign_policy_digest(policy)
    assert sealed.to_dict()["campaign"]["cell_slot"] == "cell-03"


def test_campaign_zero_caps_are_zero() -> None:
    policy = _policy(max_runs=0, max_physical_sessions=0)
    sealed = normalize_campaign(_campaign(policy))
    assert sealed is not None
    assert sealed["policy"]["max_runs"] == 0
    assert sealed["policy"]["max_physical_sessions"] == 0


def _capacity_rows(catalog: Catalog) -> list[sqlite3.Row]:
    with catalog._connection() as connection:
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(campaign_capacity)")
        }
        extra = ", cell_slot" if "cell_slot" in columns else ""
        return list(
            connection.execute(
                "SELECT kind, units, run_id, status"
                + extra
                + " FROM campaign_capacity ORDER BY capacity_id"
            )
        )


def _cell_rows(catalog: Catalog) -> list[tuple[str, str | None]]:
    with catalog._connection() as connection:
        rows = connection.execute(
            "SELECT cell_slot, run_id FROM campaign_cells ORDER BY cell_slot"
        ).fetchall()
    return [(str(row["cell_slot"]), row["run_id"]) for row in rows]


def test_bind_one_cell_does_not_steal_sibling_reservations(tmp_path: Path) -> None:
    """Reserve A then B; binding A must not rewrite B's run/token rows."""

    catalog = Catalog(tmp_path)
    policy = _policy(max_total_tokens=10_000)
    campaign_a = normalize_campaign(_campaign(policy, cell_slot="A"))
    campaign_b = normalize_campaign(_campaign(policy, cell_slot="B"))
    assert campaign_a is not None and campaign_b is not None
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_a,
        member_count=2,
        estimated_tokens=100,
        idempotency_key="key-A",
    )
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_b,
        member_count=2,
        estimated_tokens=100,
        idempotency_key="key-B",
    )
    catalog.bind_campaign_cell_run(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="A",
        run_id="run-A",
    )
    assert _cell_rows(catalog) == [("A", "run-A"), ("B", None)]
    rows = _capacity_rows(catalog)
    assert len(rows) == 4
    bound = [row["run_id"] for row in rows]
    assert bound.count("run-A") == 2, bound
    assert bound.count(None) == 2, bound
    assert "cell_slot" in rows[0].keys()
    owned_a = [row for row in rows if str(row["cell_slot"]) == "A"]
    owned_b = [row for row in rows if str(row["cell_slot"]) == "B"]
    assert len(owned_a) == 2
    assert len(owned_b) == 2
    assert {row["run_id"] for row in owned_a} == {"run-A"}
    assert {row["run_id"] for row in owned_b} == {None}
    assert {row["status"] for row in rows} == {"reserved"}


def test_release_one_pending_cell_does_not_release_sibling(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    policy = _policy(max_total_tokens=10_000)
    campaign_a = normalize_campaign(_campaign(policy, cell_slot="A"))
    campaign_b = normalize_campaign(_campaign(policy, cell_slot="B"))
    assert campaign_a is not None and campaign_b is not None
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_a,
        member_count=2,
        estimated_tokens=100,
        idempotency_key="key-A",
    )
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_b,
        member_count=2,
        estimated_tokens=100,
        idempotency_key="key-B",
    )
    catalog.release_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="B",
    )
    assert _cell_rows(catalog) == [("A", None)]
    rows = _capacity_rows(catalog)
    assert len(rows) == 4
    reserved = [row for row in rows if row["status"] == "reserved"]
    released = [row for row in rows if row["status"] == "released"]
    assert len(reserved) == 2, rows
    assert len(released) == 2, rows
    assert "cell_slot" in rows[0].keys()
    owned_a = [row for row in rows if str(row["cell_slot"]) == "A"]
    owned_b = [row for row in rows if str(row["cell_slot"]) == "B"]
    assert len(owned_a) == 2
    assert all(row["status"] == "reserved" and row["run_id"] is None for row in owned_a)
    assert owned_b
    assert all(row["status"] == "released" for row in owned_b)


def test_ninth_run_against_eight_run_policy_refused(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    policy = _policy(max_runs=8, max_total_tokens=1_000_000)
    for index in range(8):
        campaign = normalize_campaign(_campaign(policy, cell_slot=f"cell-{index}"))
        assert campaign is not None
        catalog.reserve_campaign_start(
            owner_id="owner",
            client_id="codex",
            campaign=campaign,
            member_count=1,
            estimated_tokens=10,
            idempotency_key=f"key-{index}",
        )
    ninth = normalize_campaign(_campaign(policy, cell_slot="cell-8"))
    assert ninth is not None
    with pytest.raises(CampaignReservationError) as raised:
        catalog.reserve_campaign_start(
            owner_id="owner",
            client_id="codex",
            campaign=ninth,
            member_count=1,
            estimated_tokens=10,
            idempotency_key="key-8",
        )
    assert raised.value.code == CAMPAIGN_RUN_CAP_EXHAUSTED


def test_new_idempotency_key_does_not_reuse_cell(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    campaign = normalize_campaign(_campaign(_policy(), cell_slot="cell-03"))
    assert campaign is not None
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign,
        member_count=1,
        estimated_tokens=10,
        idempotency_key="first-key",
    )
    with pytest.raises(CampaignReservationError) as raised:
        catalog.reserve_campaign_start(
            owner_id="owner",
            client_id="codex",
            campaign=campaign,
            member_count=1,
            estimated_tokens=10,
            idempotency_key="second-key",
        )
    assert raised.value.code == CAMPAIGN_CELL_SLOT_USED


def test_two_processes_one_cell_only_one_wins(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    campaign = normalize_campaign(_campaign(_policy(), cell_slot="shared-cell"))
    assert campaign is not None
    payload = {
        "root": str(tmp_path),
        "owner_id": "owner",
        "client_id": "codex",
        "campaign": campaign,
        "member_count": 1,
        "estimated_tokens": 10,
    }
    with ProcessPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_reserve_worker, {**payload, "idempotency_key": "proc-a"})
        second = pool.submit(_reserve_worker, {**payload, "idempotency_key": "proc-b"})
        codes = sorted([first.result(), second.result()])
    assert codes == ["CAMPAIGN_CELL_SLOT_USED", "OK"] or codes == ["OK", "CAMPAIGN_CELL_SLOT_USED"]
    cells = _cell_rows(catalog)
    assert len(cells) == 1
    assert cells[0][0] == "shared-cell"


def test_max_wall_zero_is_immediate_exhaustion(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    campaign = normalize_campaign(_campaign(_policy(max_wall_s=0), cell_slot="cell-0"))
    assert campaign is not None
    with pytest.raises(CampaignReservationError) as raised:
        catalog.reserve_campaign_start(
            owner_id="owner",
            client_id="codex",
            campaign=campaign,
            member_count=1,
            estimated_tokens=10,
            idempotency_key="wall-zero",
        )
    assert raised.value.code == "CAMPAIGN_WALL_EXCEEDED"


def test_settle_uses_actual_plus_sibling_reservations(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    policy = _policy(max_total_tokens=500)
    campaign_a = normalize_campaign(_campaign(policy, cell_slot="A"))
    campaign_b = normalize_campaign(_campaign(policy, cell_slot="B"))
    assert campaign_a is not None and campaign_b is not None
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_a,
        member_count=1,
        estimated_tokens=100,
        idempotency_key="key-A",
    )
    catalog.bind_campaign_cell_run(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="A",
        run_id="run-A",
    )
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign_b,
        member_count=1,
        estimated_tokens=100,
        idempotency_key="key-B",
    )
    catalog.settle_campaign_run(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="A",
        run_id="run-A",
        actual_tokens=200,
        usage_missing=False,
    )
    snap = catalog.campaign_capacity_snapshot(
        owner_id="owner", client_id="codex", campaign_id="cmp_example"
    )
    assert snap["consumed"]["tokens"] == 200
    assert snap["reserved"]["tokens"] == 300
    assert snap["remaining"]["tokens"] == 200


def test_contract_authorized_from_campaign_policy(tmp_path: Path) -> None:
    from research_swarm.contracts.compiler import compile_shared_contract
    from tests.test_issue_87_contract_compiler import _two_member_clean_result

    result = _two_member_clean_result(tmp_path, suffix="camp-auth")
    policy = _policy(max_physical_sessions=8)
    result.request["campaign"] = {
        "id": "cmp_example",
        "cell_slot": "cell-03",
        "policy": policy,
        "policy_digest": campaign_policy_digest(policy),
    }
    document = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    ).document
    assert document["audit"]["budget"]["authorized"] == 8
    warning = "budget.authorized is null"
    assert warning not in " ".join(document["audit"]["warnings"])


def test_identical_start_key_replays_without_second_reservation(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    campaign = normalize_campaign(_campaign(_policy(), cell_slot="cell-03"))
    assert campaign is not None
    first = catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign,
        member_count=1,
        estimated_tokens=10,
        idempotency_key="same-key",
    )
    replay = catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign,
        member_count=1,
        estimated_tokens=10,
        idempotency_key="same-key",
    )
    assert first["reserved"]["runs"] == replay["reserved"]["runs"] == 1
    rows = _capacity_rows(catalog)
    run_rows = [row for row in rows if row["kind"] == "run" and row["status"] != "released"]
    assert len(run_rows) == 1


def test_physical_sessions_count_retries_and_refuse_before_third(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    policy = _policy(max_physical_sessions=2)
    campaign = normalize_campaign(_campaign(policy, cell_slot="cell-03"))
    assert campaign is not None
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign,
        member_count=1,
        estimated_tokens=10,
        idempotency_key="sess",
    )
    catalog.bind_campaign_cell_run(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="cell-03",
        run_id="run-A",
    )
    catalog.reserve_campaign_session(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        session_id="s1",
        attempt_id="a1",
        run_id="run-A",
    )
    catalog.reserve_campaign_session(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        session_id="s2",
        attempt_id="a2",
        run_id="run-A",
    )
    with pytest.raises(CampaignReservationError) as raised:
        catalog.reserve_campaign_session(
            owner_id="owner",
            client_id="codex",
            campaign_id="cmp_example",
            session_id="s3",
            attempt_id="a3",
            run_id="run-A",
        )
    assert raised.value.code == CAMPAIGN_SESSION_CAP_EXHAUSTED
    replay = catalog.reserve_campaign_session(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        session_id="s1",
        attempt_id="a1",
        run_id="run-A",
    )
    assert replay["status"] == "replay"


def test_wall_clock_checked_before_session_with_advanced_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = Catalog(tmp_path)
    campaign = normalize_campaign(_campaign(_policy(max_wall_s=5), cell_slot="cell-03"))
    assert campaign is not None
    monkeypatch.setattr(
        "research_swarm.catalog.utc_now",
        lambda: "2026-09-10T00:00:00.000000Z",
    )
    catalog.reserve_campaign_start(
        owner_id="owner",
        client_id="codex",
        campaign=campaign,
        member_count=1,
        estimated_tokens=10,
        idempotency_key="wall",
    )
    catalog.bind_campaign_cell_run(
        owner_id="owner",
        client_id="codex",
        campaign_id="cmp_example",
        cell_slot="cell-03",
        run_id="run-A",
    )
    monkeypatch.setattr(
        "research_swarm.catalog.utc_now",
        lambda: "2026-09-10T00:00:06.000000Z",
    )
    with pytest.raises(CampaignReservationError) as raised:
        catalog.reserve_campaign_session(
            owner_id="owner",
            client_id="codex",
            campaign_id="cmp_example",
            session_id="late",
            attempt_id="a1",
            run_id="run-A",
        )
    assert raised.value.code == CAMPAIGN_WALL_EXCEEDED


def test_branch_budget_null_rejected_inside_campaign() -> None:
    policy = _policy()
    with pytest.raises(IntakeError, match="unbounded"):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "campaign": _campaign(policy),
                "branch_budget": {"max_per_lens": None, "max_total": 0, "max_waves": 0},
            }
        )


def test_branch_budget_null_still_unbounded_without_campaign() -> None:
    sealed = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "branch_budget": {"max_per_lens": None, "max_total": 1, "max_waves": 0},
        }
    )
    assert sealed.branch_budget is not None
    assert sealed.branch_budget["max_per_lens"] is None
