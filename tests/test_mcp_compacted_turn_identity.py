"""Compaction needs native identity and a complete turn, never a text match."""

from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest

from research_swarm.mcp_readiness import read_native_mcp_audit
from research_swarm.provider import ResourceEnvelope
from tests.test_issue_275_mcp_readiness import (
    CHECKED, PID, PROMPT, SERVER, SID, native_archive, native_rows, readiness,
)

CID = "00000000-0000-0000-0000-000000000277"
OTHER_PID = "00000000-0000-0000-0000-000000000278"
BASE_MS = int(datetime.fromisoformat(CHECKED).timestamp() * 1000)


def stamp(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat()


def update(kind, number, milliseconds, *, prompt_id=None, method="session/update", **fields):
    meta = {"eventId": f"{SID}-{number}", "agentTimestampMs": BASE_MS + milliseconds}
    if prompt_id is not None:
        meta["promptId"] = prompt_id
    return {"timestamp": (BASE_MS + milliseconds) // 1000, "method": method,
            "params": {"sessionId": SID, "update": {"sessionUpdate": kind, **fields},
                       "_meta": meta}}


def compacted_turn(connecting=False):
    original, events = native_rows(connecting)
    events[-1]["ts"] = stamp(BASE_MS + 20)
    events[0]["conversation_message_count"] = 3
    history = [
        {"type": "user", "synthetic_reason": "compaction_meta", "content": "Context."},
        {"type": "user", "content": [{"type": "text", "text": f"<user_query>\n{PROMPT}\n</user_query>"}]},
        {"type": "user", "synthetic_reason": "compaction_meta", "content": "Summary."},
    ]
    if connecting:
        history.append(deepcopy(original[1]))
    checkpoint = {"checkpoint_id": CID, "prompt_index_at_compaction": 1,
                  "compacted_history": deepcopy(history), "schema_version": 1,
                  "created_at": stamp(BASE_MS + 3)}
    history.append({"type": "assistant", "content": "Finished.", "tool_calls": []})
    updates = [
        update("user_message_chunk", 2, 1, content={"type": "text", "text": PROMPT},
               _meta={"promptIndex": 0, "modelId": "grok-4.6"}),
        update("compaction_checkpoint", 8, 3, method="_x.ai/session/update",
               checkpoint_id=CID, checkpoint_file=f"compaction_checkpoints/{CID}.json",
               prompt_index_at_compaction=1, schema_version=1, created_at=stamp(BASE_MS + 3)),
        update("tool_call", 10, 4, prompt_id=PID, toolCallId="native-call-1",
               title="team-board__read_board", status="pending", rawInput={}),
        update("tool_call_update", 12, 5, prompt_id=PID, toolCallId="native-call-1",
               status="completed", rawOutput={"entries": []}),
        update("agent_message_chunk", 15, 7, prompt_id=PID,
               content={"type": "text", "text": "Finished."}),
        update("turn_completed", 20, 21, method="_x.ai/session/update", prompt_id=PID),
    ]
    # Native extension fields use snake_case; the envelope metadata above is camelCase.
    updates[-1]["params"]["update"]["prompt_id"] = PID
    updates[-1]["params"]["_meta"].pop("promptId")
    return history, events, updates, checkpoint


def audit_compacted(history, events, updates, checkpoint, *, envelope=None, extras=()):
    files = list(extras)
    if updates is not None:
        files.append((f"{SID}/updates.jsonl", ("\n".join(map(json.dumps, updates)) + "\n").encode()))
    if checkpoint is not None:
        files.append((f"{SID}/compaction_checkpoints/{CID}.json", json.dumps(checkpoint).encode()))
    raw = native_archive(history, events, extras=files)
    return read_native_mcp_audit(raw, session_id=SID, readiness=readiness(), prompt=PROMPT,
                                expected_servers=(SERVER,), envelope=envelope or ResourceEnvelope())


def test_compacted_turn_is_bound_by_native_updates_and_complete_events():
    report = audit_compacted(*compacted_turn())
    assert report["state"] == "clear"
    assert report["prompt_id"] == PID and report["prompt_index"] == 0
    assert report["binding_source"] == "native_updates"
    assert report["members"]["updates"]["name"] == f"{SID}/updates.jsonl"
    assert report["update_lines"] == [1, 6]


def test_compacted_connecting_reminder_still_requires_its_native_pair():
    report = audit_compacted(*compacted_turn(True))
    assert report["state"] == "connecting"
    assert report["event_lines"] == [3] and report["history_lines"] == [4]


def test_buffered_acp_updates_use_native_emission_order_across_direct_checkpoints():
    history, events, updates, checkpoint = compacted_turn()
    # Grok stamps ACP at enqueue time, but emits direct xAI checkpoint messages
    # before draining older buffered ACP. Physical JSONL order is not emission order.
    checkpoint["created_at"] = stamp(BASE_MS + 6)
    updates[1]["params"]["update"]["created_at"] = checkpoint["created_at"]
    updates[1]["params"]["_meta"].update(eventId=f"{SID}-13", agentTimestampMs=BASE_MS + 6)
    updates[1], updates[2] = updates[2], updates[1]
    assert audit_compacted(history, events, updates, checkpoint)["state"] == "clear"


def test_checkpoint_creation_can_precede_its_native_notification():
    history, events, updates, checkpoint = compacted_turn()
    checkpoint["created_at"] = stamp(BASE_MS + 2)
    updates[1]["params"]["update"]["created_at"] = checkpoint["created_at"]
    assert audit_compacted(history, events, updates, checkpoint)["state"] == "clear"


def test_identical_text_in_two_turns_cannot_bind_crossed_operations():
    history, events, updates, checkpoint = compacted_turn()
    # The earlier turn has the exact same human text. Its operations carry its
    # own prompt ID and cannot be used for the later turn's receipt.
    prior = deepcopy(updates[0])
    prior["params"]["update"]["_meta"]["promptIndex"] = 0
    prior["params"]["_meta"] = {"eventId": f"{SID}-1", "agentTimestampMs": BASE_MS - 20}
    updates[0]["params"]["update"]["_meta"]["promptIndex"] = 1
    events[0]["turn_number"] = events[1]["prompt_index"] = 1
    checkpoint["prompt_index_at_compaction"] = 2
    updates[1]["params"]["update"]["prompt_index_at_compaction"] = 2
    for row in updates[2:5]:
        row["params"]["_meta"]["promptId"] = OTHER_PID
    updates.insert(0, prior)
    assert audit_compacted(history, events, updates, checkpoint)["state"] == "unverified"


def test_identical_prior_text_does_not_prevent_a_later_turn_using_its_own_identity():
    history, events, updates, checkpoint = compacted_turn()
    prior = deepcopy(updates[0])
    prior["params"]["_meta"] = {"eventId": f"{SID}-1", "agentTimestampMs": BASE_MS - 20}
    updates[0]["params"]["update"]["_meta"]["promptIndex"] = 1
    events[0]["turn_number"] = events[1]["prompt_index"] = 1
    checkpoint["prompt_index_at_compaction"] = 2
    updates[1]["params"]["update"]["prompt_index_at_compaction"] = 2
    updates.insert(0, prior)
    report = audit_compacted(history, events, updates, checkpoint)
    assert report["state"] == "clear" and report["prompt_index"] == 1


@pytest.mark.parametrize("damage", [
    "no_updates", "no_index", "bool_index", "wrong_index", "wrong_human_session",
    "different_prompt_bytes", "duplicate_human", "foreign_operation", "missing_operation_identity",
    "wrong_completion", "no_completion", "duplicate_completion", "late_operation",
    "duplicate_event", "wrong_event_session", "clock_reversal", "bool_timestamp",
    "response_before_request", "unfinished_operation", "duplicate_operation", "missing_identity_event",
    "missing_end_event", "missing_checkpoint", "foreign_checkpoint", "checkpoint_drift",
    "counter_is_not_turn_index", "connecting_event_without_history", "history_without_connecting_event",
    "connecting_hash_drift", "contradictory_human_header", "contradictory_completion_header",
    "bool_checkpoint_counter", "bool_checkpoint_schema", "checkpoint_from_future",
])
def test_incomplete_or_contradictory_compacted_proof_stays_unknown(damage):
    history, events, updates, checkpoint = compacted_turn("connecting" in damage)
    if damage == "no_updates": updates = None
    elif damage == "no_index": updates[0]["params"]["update"]["_meta"].pop("promptIndex")
    elif damage == "bool_index": updates[0]["params"]["update"]["_meta"]["promptIndex"] = False
    elif damage == "wrong_index": updates[0]["params"]["update"]["_meta"]["promptIndex"] = 1
    elif damage == "wrong_human_session": updates[0]["params"]["sessionId"] = OTHER_PID
    elif damage == "different_prompt_bytes": updates[0]["params"]["update"]["content"]["text"] = "Another task."
    elif damage == "duplicate_human":
        duplicate = deepcopy(updates[0])
        duplicate["params"]["_meta"].update(eventId=f"{SID}-3", agentTimestampMs=BASE_MS + 2)
        updates.insert(1, duplicate)
    elif damage == "foreign_operation": updates[2]["params"]["_meta"]["promptId"] = OTHER_PID
    elif damage == "missing_operation_identity": updates[2]["params"]["_meta"].pop("promptId")
    elif damage == "wrong_completion": updates[-1]["params"]["update"]["prompt_id"] = OTHER_PID
    elif damage == "no_completion": updates.pop()
    elif damage == "duplicate_completion":
        duplicate = deepcopy(updates[-1])
        duplicate["params"]["_meta"].update(eventId=f"{SID}-21", agentTimestampMs=BASE_MS + 22)
        updates.append(duplicate)
    elif damage == "late_operation":
        late = deepcopy(updates[2])
        late["params"]["_meta"].update(eventId=f"{SID}-21", agentTimestampMs=BASE_MS + 22)
        updates.append(late)
    elif damage == "duplicate_event": updates[3]["params"]["_meta"]["eventId"] = updates[2]["params"]["_meta"]["eventId"]
    elif damage == "wrong_event_session": updates[2]["params"]["_meta"]["eventId"] = f"{OTHER_PID}-10"
    elif damage == "clock_reversal": updates[3]["params"]["_meta"]["agentTimestampMs"] = BASE_MS + 2
    elif damage == "bool_timestamp": updates[3]["params"]["_meta"]["agentTimestampMs"] = True
    elif damage == "response_before_request":
        updates[3]["params"]["_meta"].update(eventId=f"{SID}-9", agentTimestampMs=BASE_MS + 3)
    elif damage == "unfinished_operation": updates.pop(3)
    elif damage == "duplicate_operation":
        duplicate = deepcopy(updates[2])
        duplicate["params"]["_meta"].update(eventId=f"{SID}-11", agentTimestampMs=BASE_MS + 4)
        updates.insert(3, duplicate)
    elif damage == "missing_identity_event": events.pop(1)
    elif damage == "missing_end_event": events.pop()
    elif damage == "missing_checkpoint": checkpoint = None
    elif damage == "foreign_checkpoint": updates[1]["params"]["update"]["checkpoint_file"] = f"../{CID}.json"
    elif damage == "checkpoint_drift": checkpoint["compacted_history"][0]["content"] = "Changed."
    elif damage == "counter_is_not_turn_index":
        updates[0]["params"]["update"]["_meta"]["promptIndex"] = 1
    elif damage == "connecting_event_without_history":
        history.pop(3)
        checkpoint["compacted_history"].pop(3)
    elif damage == "history_without_connecting_event": events.pop(2)
    elif damage == "connecting_hash_drift": events[2]["reminder_sha256"] = "0" * 64
    elif damage == "contradictory_human_header": updates[0]["params"]["_meta"]["promptId"] = OTHER_PID
    elif damage == "contradictory_completion_header": updates[-1]["params"]["_meta"]["promptId"] = OTHER_PID
    elif damage == "bool_checkpoint_counter": checkpoint["prompt_index_at_compaction"] = True
    elif damage == "bool_checkpoint_schema": checkpoint["schema_version"] = True
    elif damage == "checkpoint_from_future":
        checkpoint["created_at"] = stamp(BASE_MS + 4)
        updates[1]["params"]["update"]["created_at"] = checkpoint["created_at"]
    assert audit_compacted(history, events, updates, checkpoint)["state"] == "unverified"


@pytest.mark.parametrize("damage", ["truncated", "duplicate_member", "compressed_limit", "member_limit", "unsafe_member"])
def test_compacted_alternative_keeps_native_archive_and_resource_controls(damage):
    history, events, updates, checkpoint = compacted_turn()
    extras = []
    envelope = ResourceEnvelope()
    if damage == "truncated":
        extras.append((f"{SID}/updates.jsonl", b'{"params":{}}'))
        updates = None
    elif damage == "duplicate_member": extras.append((f"{SID}/updates.jsonl", b"{}\n"))
    elif damage == "unsafe_member": extras.append((f"{SID}/../updates.jsonl", b"{}\n"))
    elif damage == "compressed_limit":
        from dataclasses import replace
        envelope = replace(envelope, max_trace_compressed_bytes=1)
    else:
        from dataclasses import replace
        envelope = replace(envelope, max_trace_member_bytes=1)
    report = audit_compacted(history, events, updates, checkpoint, envelope=envelope, extras=extras)
    assert report["state"] == "unverified"
