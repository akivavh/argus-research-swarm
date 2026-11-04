"""Derived native call unions do not alter physical attempts or usage."""
from copy import deepcopy

import pytest

from research_swarm.web_followup import receipt_block

SESSION = "1b753022-d550-44aa-b8db-e849e2b7acb3"
OTHER = "e6d31ff4-192a-4315-b245-6c6b93643186"


def call(**changes):
    return {"call_id": "fetch-1", "tool_name": "WebFetch", "status": "completed",
            "arguments_sha256": "a" * 64, "result_sha256": "b" * 64, **changes}


def result_for(*observations):
    attempts = []
    for index, (session, rows) in enumerate(observations):
        aid = f"attempt:{index}"
        receipt = {"attempt_id": aid, "provider_call_count": 1, "total_tokens": 5,
                   "tool_receipts": rows, **({"session_id": session} if session else {})}
        attempts.append({"attempt_id": aid, "branch_id": "branch:roster:lens",
                         "session_id": session, "receipt": receipt, "started_at": "observed"})
    return {"telemetry": {"web_followup": {"targets": {}, "branches": {}}},
            "attempts": attempts, "roster_bindings": {"branch:roster:lens": {"member_id": "lens"}}}


def run_metrics(result):
    return receipt_block(result, None)["metrics"]["run"]


def test_two_full_exports_of_the_same_session_count_one_native_call():
    result = result_for((SESSION, [call()]), (SESSION, [call()]))
    before = deepcopy(result)
    metrics = run_metrics(result)
    assert metrics["tool_calls"]["WebFetch"] == metrics["completed_calls"]["WebFetch"] == 1
    assert metrics["provider_calls"] == metrics["invoked_attempts"] == 2
    assert metrics["observed_tokens"] == metrics["total_tokens"] == 10
    assert result == before


@pytest.mark.parametrize("session,call_id", [(OTHER, "fetch-1"), (SESSION, "fetch-2")])
def test_different_native_sessions_or_call_ids_remain_distinct(session, call_id):
    metrics = run_metrics(result_for((SESSION, [call()]), (session, [call(call_id=call_id)])))
    assert metrics["tool_calls"]["WebFetch"] == metrics["completed_calls"]["WebFetch"] == 2
    assert metrics["provider_calls"] == metrics["invoked_attempts"] == 2


def test_observed_then_completed_is_one_call_with_its_coherent_final_state():
    metrics = run_metrics(result_for((SESSION, [call(status="observed", result_sha256=None)]),
                                     (SESSION, [call(status="completed")])))
    assert metrics["attempted_calls"]["WebFetch"] == metrics["completed_calls"]["WebFetch"] == 1
    assert metrics["failed_calls"]["WebFetch"] == 0


def test_later_partial_export_does_not_erase_a_coherent_terminal_observation():
    metrics = run_metrics(result_for((SESSION, [call()]),
                                     (SESSION, [call(status="observed", result_sha256=None)])))
    assert metrics["attempted_calls"]["WebFetch"] == metrics["completed_calls"]["WebFetch"] == 1
    assert metrics["tool_call_identity_conflicts"] == []


@pytest.mark.parametrize("field,value", [("tool_name", "WebSearch"),
    ("arguments_sha256", "c" * 64), ("result_sha256", "c" * 64), ("status", "failed")])
def test_same_native_identity_with_conflicting_observations_is_explicitly_unverified(field, value):
    result = result_for((SESSION, [call()]), (SESSION, [call(**{field: value})]))
    before = deepcopy(result)
    metrics = run_metrics(result)
    assert metrics["tool_call_counts_status"] == "unverified"
    conflict = metrics["tool_call_identity_conflicts"][0]
    assert conflict["session_id"] == SESSION and conflict["call_id"] == "fetch-1"
    assert field in conflict["conflicting_fields"]
    assert sum(metrics["completed_calls"].values()) == sum(metrics["failed_calls"].values()) == 0
    if field == "tool_name":
        assert sum(metrics["attempted_calls"].values()) == 0
        assert metrics["unclassified_tool_call_identities"] == 1
    else:
        assert metrics["attempted_calls"]["WebFetch"] == 1
    assert metrics["provider_calls"] == metrics["invoked_attempts"] == 2
    assert metrics["observed_tokens"] == 10 and result == before


@pytest.mark.parametrize("missing", ["session_id", "call_id"])
def test_missing_native_identity_keeps_attempt_index_fallback_explicit(missing):
    row = call()
    if missing == "call_id":
        row.pop("call_id")
    session = None if missing == "session_id" else SESSION
    metrics = run_metrics(result_for((session, [row]), (session, [row])))
    assert metrics["tool_calls"]["WebFetch"] == 2
    assert metrics["tool_call_counts_status"] == "identity_fallback"
    assert len(metrics["tool_call_identity_fallbacks"]) == 2
    assert all(missing in row["missing_fields"] for row in metrics["tool_call_identity_fallbacks"])
