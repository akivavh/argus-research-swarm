"""Report why native proof is unverified without manufacturing identity."""

import hashlib
import json

from research_swarm.mcp_readiness import read_native_mcp_audit
from research_swarm.provider import ResourceEnvelope
from tests.test_issue_275_mcp_readiness import (
    PROMPT, SERVER, SID, native_archive, native_rows, readiness,
)


def test_compacted_prompt_keeps_unverified_identity_and_names_the_failed_guard():
    history, events = native_rows(False)
    history[0].pop("prompt_index")
    history[0]["content"][0]["text"] = f"<user_query>\n{PROMPT}\n</user_query>"
    history.insert(0, {"type": "user", "synthetic_reason": "compaction_meta",
                       "content": "Compaction metadata."})
    history.insert(2, {"type": "user", "synthetic_reason": "compaction_meta",
                       "content": "Retained context summary."})
    raw = native_archive(history, events)
    before = hashlib.sha256(raw).hexdigest()
    report = read_native_mcp_audit(raw, session_id=SID, readiness=readiness(),
        prompt=PROMPT, expected_servers=(SERVER,), envelope=ResourceEnvelope())

    assert report["state"] == "unverified"
    assert report["reason"] == "native_mcp_history_unverified"
    assert report["diagnostic"] == {
        "exception_type": "ValueError",
        "guard_failure": "current_prompt_missing_or_ambiguous",
    }
    assert report["prompt_index"] == 0
    assert report["members"]["history"]["name"] == f"{SID}/chat_history.jsonl"
    assert hashlib.sha256(raw).hexdigest() == before == report["trace_sha256"]


def test_untrusted_parser_exception_text_is_not_exposed_in_diagnostics():
    history, events = native_rows(False)
    value = readiness()
    private_marker = "PRIVATE_NATIVE_DIAGNOSTIC_INPUT"
    value["checkedAt"] = private_marker
    report = read_native_mcp_audit(native_archive(history, events), session_id=SID,
        readiness=value, prompt=PROMPT, expected_servers=(SERVER,),
        envelope=ResourceEnvelope())

    assert report["state"] == "unverified"
    assert report["reason"] == "native_mcp_history_unverified"
    assert report["diagnostic"] == {
        "exception_type": "ValueError", "guard_failure": "unclassified_parse_failure",
    }
    assert private_marker not in json.dumps(report)


def test_resource_limit_remains_enforced_and_gets_a_safe_diagnostic():
    history, events = native_rows(False)
    raw = native_archive(history, events)
    report = read_native_mcp_audit(raw, session_id=SID, readiness=readiness(),
        prompt=PROMPT, expected_servers=(SERVER,),
        envelope=ResourceEnvelope(max_trace_compressed_bytes=len(raw) - 1))

    assert report["state"] == "unverified"
    assert report["diagnostic"] == {
        "exception_type": "ValueError", "guard_failure": "compressed_limit",
    }
    assert report["members"] == {}
