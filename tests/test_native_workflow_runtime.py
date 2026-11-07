from copy import deepcopy
import os
from pathlib import Path

import pytest

from research_swarm.native_workflow_runtime import native_session_dir, native_terminal_origin
from research_swarm.provider import ProviderError


SID = "00000000-0000-4000-8000-000000000173"
WID = "wf_" + "a" * 32
PID = "workflow-completed-" + WID + "-4"


def completed():
    state = {"run_id": WID, "revision": 4, "status": "complete", "name": "deep-research",
             "agent_budget": 6, "agents_used": 1, "current_phase": "Report",
             "journal_path": f"workflows/{WID}/journal.jsonl",
             "agents": [{"agent_id": "00000000-0000-4000-8000-000000000174", "state": "done"}],
             "history": [{"at": "2026-11-06T00:00:00Z"}]}
    notice = {"sessionId": SID, "update": {"sessionUpdate": "workflow_updated", **{
        key: state[key] for key in ("run_id", "revision", "status", "name", "agent_budget", "agents_used", "current_phase")
    }}}
    events = [
        {"type": "turn_started", "turn_number": 2, "session_id": SID, "ts": "2026-11-06T00:00:01Z"},
        {"type": "prompt_identity_bound", "prompt_id": PID, "prompt_index": 2,
         "session_id": SID, "ts": "2026-11-06T00:00:01Z"},
        {"type": "turn_ended", "turn_number": 2, "session_id": SID, "ts": "2026-11-06T00:00:02Z"},
    ]
    return {"version": 4, "script_revision": 0, "state": state}, notice, events


def origin(manifest, notice, events, prompts=()):
    return native_terminal_origin(manifest, notice, events, parent_session_id=SID,
                                  workflow_id=WID, agent_budget=6, client_prompt_ids=set(prompts))


def test_terminal_requires_persisted_outcome_and_native_parent_completion():
    manifest, notice, events = completed()
    result = origin(manifest, notice, events)
    assert result["prompt_id"] == PID and result["client_keepalive"] is False
    assert result["workflow_id"] == WID and result["session_id"] == SID
    assert origin(manifest, notice, events[:-1]) is None
    assert origin(manifest, notice, []) is None
    later = deepcopy(events) + [{"type": "turn_started", "turn_number": 3}]
    assert origin(manifest, notice, later) is None
    unrelated_end = deepcopy(events[:-1]) + [
        {"type": "turn_started", "turn_number": 3}, {"type": "turn_ended", "turn_number": 3},
    ]
    with pytest.raises(ProviderError):
        origin(manifest, notice, unrelated_end)
    notice["update"]["revision"] = 3
    assert origin(manifest, notice, events) is None


@pytest.mark.parametrize("corruption", ["owner", "journal", "budget", "client_origin"])
def test_foreign_or_unproved_native_origin_cannot_complete(corruption):
    manifest, notice, events = completed()
    prompts = ()
    if corruption == "owner":
        notice["sessionId"] = "00000000-0000-4000-8000-000000000999"
    elif corruption == "journal":
        manifest["state"]["journal_path"] = "../foreign.jsonl"
    elif corruption == "budget":
        manifest["state"]["agents_used"] = 7
    else:
        prompts = (PID,)
    with pytest.raises(ProviderError):
        origin(manifest, notice, events, prompts)


def test_session_lookup_rejects_traversal_and_ambiguous_owned_directories(tmp_path):
    one = tmp_path / "sessions/one" / SID
    one.mkdir(parents=True)
    assert native_session_dir(tmp_path, SID) == one
    with pytest.raises(ProviderError):
        native_session_dir(tmp_path, "../outside")
    (tmp_path / "sessions/two" / SID).mkdir(parents=True)
    with pytest.raises(ProviderError):
        native_session_dir(tmp_path, SID)


def test_session_lookup_reads_owned_native_paths_beyond_windows_max_path(tmp_path):
    home = tmp_path / ("owned-" + "h" * 70)
    target = home / "sessions" / ("encoded-cwd-" + "w" * 100) / SID
    assert len(str(target)) > 260
    extended = Path("\\\\?\\" + str(target)) if os.name == "nt" else target
    extended.mkdir(parents=True)
    (extended / "summary.json").write_text('{"owned":true}', encoding="utf-8")
    found = native_session_dir(home, SID)
    assert (found / "summary.json").read_text(encoding="utf-8") == '{"owned":true}'
    assert found.samefile(extended)


def test_native_observer_defers_file_reads_while_the_native_writer_can_replace_state(tmp_path):
    from research_swarm.native_workflow_runtime import native_outcome_manifest

    target = tmp_path / "state.json"
    reads = []
    def observe():
        reads.append(target)
        return target.read_bytes()
    # An absent/replaced live file must not be opened. Windows native writes
    # remove then rename, and even a delete-shared read blocks replacement.
    for status in ("running", "paused", "pending"):
        assert native_outcome_manifest({"update": {"status": status}}, observe) is None
    assert not reads
    target.write_bytes(b'{"revision":2,"status":"complete"}')
    assert native_outcome_manifest({"update": {"status": "complete"}}, observe) == {
        "revision": 2, "status": "complete",
    }
    assert reads == [target]
