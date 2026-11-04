"""Real adapter/controller publication with injected cumulative session exports."""
import base64
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import tarfile

from research_swarm.provider import GrokCLIProvider, physical_attempt_slug
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_dynamic_controller import claim, output, source
from tests.test_issue_94_cancelled_envelope import _end_turn_envelope, _session_id_from_command
from tests.test_runtime_contract_policy import catalog_result


def test_accumulated_native_call_survives_real_adapter_resume_and_sealed_readback(tmp_path, monkeypatch):
    def no_network(*_args, **_kwargs):
        raise AssertionError("This adapter replay cannot use the network")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    locator = "https://example.test/argus/retained-policy"
    quote = "Argus preserves exact evidence before publishing a claim."
    payload = output(sources=[source("page", locator, kind="material", authority="primary_publisher",
        scope="about_the_world", access_state="retrieved")], claims=[claim("finding", "page", quote, quote)])
    fixture = Path(__file__).parent / "fixtures" / "issue223"
    request = json.loads((fixture / "constraints-webfetch-request.json").read_text())
    update = json.loads((fixture / "constraints-webfetch-update.json").read_text())
    request.update(id="argus-retained-native-fetch", arguments=json.dumps({"url": locator}))
    update.update(toolCallId=request["id"], title=f"Fetch: {locator}", status="completed",
                  rawInput={"variant": "WebFetch", "url": locator})
    native = [{"role": "assistant", "tool_calls": [request]},
              {"type": "tool_result", "tool_call_id": request["id"], "content": quote}, update]
    workers, exports, returned_receipts = [], [], []

    def runner(command, **_kwargs):
        if len(command) > 1 and command[1] == "trace":
            sid = command[2]
            documents = [{"session_id": sid, "requested_model": "grok-4.6",
                          "resolved_model": "grok-4.6-build"}, *deepcopy(native)]
            # Each new export retains the earlier native call/history and adds
            # this attempt's assistant response. These are two cumulative TARs.
            documents.extend({"role": "assistant", "text": json.dumps(payload), "attempt_observation": i}
                             for i in range(len(workers)))
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(documents).encode()
                member = tarfile.TarInfo("trace/events.json")
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            path = Path(command[command.index("--output") + 1])
            path.write_bytes(raw.getvalue())
            exports.append({"session_id": sid, "path": path, "sha256": hashlib.sha256(raw.getvalue()).hexdigest()})
            return subprocess.CompletedProcess(command, 0, "{}", "")
        assert "--prompt-file" in command
        workers.append(list(command))
        assert len(workers) <= 2, "sealed budget must stop the next discovery repair"
        envelope = _end_turn_envelope(sessionId=_session_id_from_command(command), structuredOutput=payload,
            text=json.dumps(payload), usage={"input_tokens": 1, "output_tokens": 0, "total_tokens": 1})
        return subprocess.CompletedProcess(command, 0, json.dumps(envelope), "")

    provider = GrokCLIProvider(runner=runner, catalog_runner=lambda command, **_kwargs: catalog_result(command),
                               allow_unisolated_test_provider=True)
    original_invoke = provider.invoke
    def capture(bound):
        result = original_invoke(bound)
        returned_receipts.append(result.receipt.to_dict())
        return result
    monkeypatch.setattr(provider, "invoke", capture)
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run_id = service.start_research({"question": "Argus cumulative trace accounting", "deliverable": "Retained evidence",
        "usage_budget": {"max_total_tokens": 2, "acknowledge_over_estimate": True}},
        roster=minimal_qualified_roster(), idempotency_key="cumulative-adapter")["run_id"]
    service.supervise(run_id)
    def read(name):
        return json.loads(base64.b64decode(service.read_artifact(run_id, name)["data_base64"]))
    receipt = read("run-receipt-v1")
    block = read("web-followup-v1")
    terminal = service.get_research(run_id, include_record=True)
    attempts = terminal["result"]["attempts"]
    assert len(workers) == len(exports) == len(attempts) == len(receipt["provider_receipts"]) == 2
    assert "--resume" not in workers[0] and "--resume" in workers[1]
    sid = _session_id_from_command(workers[0])
    assert _session_id_from_command(workers[1]) == sid == exports[0]["session_id"] == exports[1]["session_id"]
    assert exports[0]["sha256"] != exports[1]["sha256"]
    assert attempts[0]["outcome"]["code"] == "SEARCH_PLAN_NOT_FOLLOWED"
    assert attempts[1]["retry_of_attempt_id"] == attempts[0]["attempt_id"]
    assert receipt["search_plan"]["members"]["principal"]["first_attempt"]["missing_tools"] == ["XSearch"]
    assert terminal["result"]["telemetry"]["budget_stop_reason"] == "USAGE_BUDGET_EXHAUSTED"
    assert receipt["web_followup"] == block
    archive = service.catalog.archive(run_id).path
    unchanged = {}
    for attempt, exported, returned, final in zip(attempts, exports, returned_receipts, receipt["provider_receipts"], strict=True):
        directory = archive / "provider" / physical_attempt_slug(attempt["attempt_id"])
        native_receipt = json.loads((directory / "receipt.json").read_text())
        assert native_receipt == returned == attempt["receipt"] == final
        assert native_receipt["session_id"] == sid and native_receipt["provider_call_count"] == 1
        assert native_receipt["total_tokens"] == 1 and len(native_receipt["tool_receipts"]) == 1
        assert native_receipt["tool_receipts"][0]["call_id"] == request["id"]
        assert native_receipt["trace_sha256"] == exported["sha256"] == hashlib.sha256(exported["path"].read_bytes()).hexdigest()
        for path in (directory / "receipt.json", directory / "stdout.json", exported["path"]):
            unchanged[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert returned_receipts[0]["tool_receipts"] == returned_receipts[1]["tool_receipts"]
    for metrics in (block["metrics"]["run"], block["metrics"]["run"]["phases"]["discovery"],
                    block["metrics"]["members"]["principal"]["phases"]["discovery"]):
        assert metrics["provider_calls"] == metrics["invoked_attempts"] == metrics["observed_tokens"] == 2
        assert metrics["tool_calls"]["WebFetch"] == 1
        assert metrics["completed_calls"]["WebFetch"] == int(
            returned_receipts[0]["tool_receipts"][0]["status"] in {"completed", "success"})
    assert service.verify_run(run_id)["valid"] is True
    service.supervise(run_id)
    assert service.get_research(run_id)["state"] == "COMPLETED"
    assert len(workers) == len(exports) == 2 and read("web-followup-v1") == block
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == sha for path, sha in unchanged.items())
