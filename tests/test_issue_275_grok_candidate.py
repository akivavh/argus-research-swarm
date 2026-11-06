"""An operator-only candidate stays pinned across detached workers and resumes."""

import base64
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from research_swarm.grok_candidate import (
    CANDIDATE_PATH_ENV, CANDIDATE_SHA_ENV, load_grok_candidate,
)
from research_swarm.grok_isolation import GrokIsolationError, DEFAULT_GROK_BINARY_PIN
from research_swarm.provider import GrokCLIProvider, ProviderError, verify_grok_provider_preflight_receipt
from tests.test_runtime_contract_policy import invocation, catalog_result
import subprocess
import sys
import time
from research_swarm.service import ResearchService, ServiceError
from research_swarm.catalog import Catalog
from tests.test_dynamic_controller import request


def candidate_files(tmp_path):
    executable = tmp_path / "candidate.exe"
    executable.write_bytes(b"isolated candidate fixture web_search web_fetch")
    body = {"schema_version": "grok-candidate.v1", "executable": str(executable),
            "binary_pin": {"version": "1.0.45", "build": "fixture", "channel": "stable",
                           "sha256": hashlib.sha256(executable.read_bytes()).hexdigest()},
            "require_mcp_ready": True}
    manifest = tmp_path / "candidate.json"
    manifest.write_text(json.dumps(body))
    env = {CANDIDATE_PATH_ENV: str(manifest),
           CANDIDATE_SHA_ENV: hashlib.sha256(manifest.read_bytes()).hexdigest()}
    return manifest, executable, body, env


def configured_service(tmp_path, monkeypatch):
    manifest, executable, body, env = candidate_files(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "archive"
    service = ResearchService(root=root, owner_id="owner", client_id="client",
                              catalog=Catalog(root), launcher=lambda _: None)
    return service, manifest, executable, body, env


def test_candidate_is_absent_by_default_and_does_not_rotate_the_default_pin():
    assert load_grok_candidate({}) is None
    assert DEFAULT_GROK_BINARY_PIN.version == "1.0.46"
    assert GrokCLIProvider().require_mcp_ready is False


def test_operator_manifest_is_exactly_pinned_and_contains_no_credentials(tmp_path):
    manifest, executable, body, env = candidate_files(tmp_path)
    candidate = load_grok_candidate(env)
    assert candidate.executable == executable
    assert candidate.binary_pin.sha256 == body["binary_pin"]["sha256"]
    assert candidate.require_mcp_ready is True
    assert candidate.child_environment() == env
    assert candidate.snapshot()["manifest_sha256"] == env[CANDIDATE_SHA_ENV]
    candidate.assert_unchanged()


@pytest.mark.parametrize("damage", ["missing_hash", "missing_path", "bad_hash", "malformed", "unknown", "credentials", "not_strict", "relative_executable"])
def test_invalid_operator_configuration_fails_before_any_provider_command(tmp_path, damage):
    manifest, executable, body, env = candidate_files(tmp_path)
    if damage == "missing_hash":
        env.pop(CANDIDATE_SHA_ENV)
    elif damage == "missing_path":
        env.pop(CANDIDATE_PATH_ENV)
    elif damage == "bad_hash":
        env[CANDIDATE_SHA_ENV] = "0" * 64
    else:
        if damage == "unknown": body["requested_model"] = "grok-other"
        if damage == "credentials": body["api_key"] = "never-print-this-fixture"
        if damage == "not_strict": body["require_mcp_ready"] = False
        if damage == "relative_executable": body["executable"] = "candidate.exe"
        manifest.write_text("{" if damage == "malformed" else json.dumps(body))
        env[CANDIDATE_SHA_ENV] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    with pytest.raises(GrokIsolationError) as captured:
        load_grok_candidate(env)
    assert "never-print-this-fixture" not in str(captured.value)


@pytest.mark.parametrize("target", ["manifest", "binary"])
def test_manifest_or_executable_drift_is_rejected_even_after_loading(tmp_path, target):
    manifest, executable, body, env = candidate_files(tmp_path)
    candidate = load_grok_candidate(env)
    (manifest if target == "manifest" else executable).write_bytes(b"changed")
    with pytest.raises(GrokIsolationError):
        candidate.assert_unchanged()


def test_reparse_manifest_is_rejected_without_reading_it(tmp_path, monkeypatch):
    manifest, executable, body, env = candidate_files(tmp_path)
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == manifest or original(p))
    with pytest.raises(GrokIsolationError):
        load_grok_candidate(env)


def test_windows_cim_inherits_only_candidate_path_and_digest(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    exported = service._windows_supervisor_environment({**env, "SECRET": "not-exported"})
    assert exported == env
    args = service._windows_cim_create_arguments(["python", "worker"], exported)
    encoded = args["CommandLine"].split("-EncodedCommand ", 1)[1].strip('"')
    script = base64.b64decode(encoded).decode("utf-16le")
    assert CANDIDATE_PATH_ENV in script and env[CANDIDATE_SHA_ENV] in script
    assert "not-exported" not in script


def test_default_service_provider_remains_live_and_receives_operator_candidate(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    captured = {}
    class CapturingProvider:
        def __init__(self, **kwargs): captured.update(kwargs)
    monkeypatch.setattr("research_swarm.provider.GrokCLIProvider", CapturingProvider)
    started = service.start_research(request(), idempotency_key="candidate-start",
                                     allow_controller_owned_topology=True)
    service._make_controller(started["run_id"], supervisor_id="s", lease_token="l", fencing_token=1)
    candidate = captured["operator_candidate"]
    assert candidate.executable == executable and candidate.binary_pin.sha256 == body["binary_pin"]["sha256"]
    assert service._configured_provider_context()["provider_kind"] == "grok_cli_live"
    assert service._configured_provider_context()["test_mode"] is False
    sealed = json.loads((service.root / "runs" / started["run_id"] / "provider-configuration.v1.json").read_text())
    assert sealed == candidate.snapshot()


def test_run_binding_blocks_candidate_removal_or_replacement_on_resume(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    started = service.start_research(request(), idempotency_key="candidate-resume",
                                     allow_controller_owned_topology=True)
    monkeypatch.delenv(CANDIDATE_PATH_ENV)
    monkeypatch.delenv(CANDIDATE_SHA_ENV)
    other = ResearchService(root=service.root, owner_id="owner", client_id="client",
                            catalog=service.catalog, launcher=lambda _: None)
    with pytest.raises(ServiceError):
        other._make_controller(started["run_id"], supervisor_id="s", lease_token="l", fencing_token=1)


def test_removing_both_candidate_binding_and_operator_selection_cannot_resume_as_default(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    started = service.start_research(request(), idempotency_key="candidate-binding-removed",
                                     allow_controller_owned_topology=True)
    run_root = service.root / "runs" / started["run_id"]
    (run_root / "provider-configuration.v1.json").unlink()
    monkeypatch.delenv(CANDIDATE_PATH_ENV)
    monkeypatch.delenv(CANDIDATE_SHA_ENV)
    other = ResearchService(root=service.root, owner_id="owner", client_id="client",
                            catalog=service.catalog, launcher=lambda _: None)
    with pytest.raises(ServiceError) as captured:
        other._make_controller(started["run_id"], supervisor_id="s", lease_token="l", fencing_token=1)
    assert captured.value.code == "BLOCKED_PROVIDER_CANDIDATE_DRIFT"


def test_posix_detached_worker_inherits_the_same_pinned_identity(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    started = service.start_research(request(), idempotency_key="candidate-posix",
                                     allow_controller_owned_topology=True)
    captured = {}
    def popen(command, **kwargs): captured.update(kwargs)
    import research_swarm.service as module
    monkeypatch.setattr(module, "os", SimpleNamespace(name="posix", environ=dict(os.environ), getcwd=os.getcwd))
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    service._launch_detached(started["run_id"])
    inherited = captured["env"]
    worker = load_grok_candidate(inherited)
    assert worker.snapshot() == load_grok_candidate(env).snapshot()
    assert captured["start_new_session"] is True


def test_request_and_late_ambient_configuration_cannot_select_a_candidate(tmp_path, monkeypatch):
    monkeypatch.delenv(CANDIDATE_PATH_ENV, raising=False)
    monkeypatch.delenv(CANDIDATE_SHA_ENV, raising=False)
    root = tmp_path / "archive"
    service = ResearchService(root=root, owner_id="owner", client_id="client",
                              catalog=Catalog(root), launcher=lambda _: None)
    manifest, executable, body, env = candidate_files(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ServiceError) as rejected:
        service.start_research({**request(), "provider_configuration": load_grok_candidate(env).snapshot()},
                               idempotency_key="request-cannot-select-candidate",
                               allow_controller_owned_topology=True)
    assert rejected.value.code == "INVALID_RESEARCH_REQUEST"
    started = service.start_research(request(), idempotency_key="late-ambient-cannot-select-candidate",
                                     allow_controller_owned_topology=True)
    captured = {}
    import research_swarm.service as module
    monkeypatch.setattr(module, "os", SimpleNamespace(name="posix", environ=dict(os.environ), getcwd=os.getcwd))
    monkeypatch.setattr(module.subprocess, "Popen", lambda command, **kwargs: captured.update(kwargs))
    service._launch_detached(started["run_id"])
    assert CANDIDATE_PATH_ENV not in captured["env"] and CANDIDATE_SHA_ENV not in captured["env"]
    assert not (root / "runs" / started["run_id"] / "provider-configuration.v1.json").exists()


def test_real_provider_uses_candidate_without_changing_model_or_tool_policy(tmp_path):
    manifest, executable, body, env = candidate_files(tmp_path)
    def catalog(command, **kwargs):
        result = catalog_result(command)
        if "--help" in command:
            result.stdout += "\n--require-mcp-ready\n--mcp-ready-timeout-secs <SECONDS>\n"
        return result
    provider = GrokCLIProvider(operator_candidate=load_grok_candidate(env),
                               runner=lambda *a, **k: None, catalog_runner=catalog,
                               allow_unisolated_test_provider=True)
    command = provider.build_command(invocation(tmp_path), tmp_path / "prompt.md")
    assert command[0] == str(executable)
    assert command[command.index("--model") + 1] == "grok-4.6"
    assert "--require-mcp-ready" in command and "--permission-mode" in command and "--sandbox" in command
    preflight = provider.preflight()
    assert preflight["operator_candidate"] == load_grok_candidate(env).snapshot()
    verify_grok_provider_preflight_receipt(preflight)
    with pytest.raises(ProviderError):
        GrokCLIProvider(operator_candidate=load_grok_candidate(env), requested_model="other-model")


def test_provider_rechecks_candidate_drift_before_prompt_even_with_cached_preflight(tmp_path):
    manifest, executable, body, env = candidate_files(tmp_path)
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, "", "must not run")
    def catalog(command, **kwargs):
        result = catalog_result(command)
        if "--help" in command:
            result.stdout += "\n--require-mcp-ready\n--mcp-ready-timeout-secs <SECONDS>\n"
        return result
    provider = GrokCLIProvider(operator_candidate=load_grok_candidate(env), runner=runner,
                               catalog_runner=catalog, allow_unisolated_test_provider=True)
    provider.preflight()
    manifest.write_bytes(b"changed")
    with pytest.raises(ProviderError):
        provider.invoke(invocation(tmp_path))
    assert calls == []


@pytest.mark.parametrize("archived_candidate", [False, True])
def test_reconciliation_retains_only_the_archived_candidate_identity(tmp_path, archived_candidate):
    from tests.test_issue_275_mcp_readiness import _native_provider_invocation, SID
    existing, bound = _native_provider_invocation(tmp_path)
    manifest, executable, body, env = candidate_files(tmp_path)
    candidate = load_grok_candidate(env)
    provider = GrokCLIProvider(operator_candidate=candidate, runner=existing._runner,
                               catalog_runner=existing._catalog_runner,
                               allow_unisolated_test_provider=True)
    result = (provider if archived_candidate else existing).invoke(bound)
    recovered = provider.reconcile(SID, trace_dir=tmp_path)
    assert recovered.operator_candidate_sha256 == (candidate.manifest_sha256 if archived_candidate else None)
    assert recovered.preflight_sha256 == result.receipt.preflight_sha256


def test_real_detached_worker_reads_same_candidate_and_constructs_live_provider(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    started = service.start_research(request(), idempotency_key="real-config-worker",
                                     allow_controller_owned_topology=True)
    result_path = tmp_path / "worker-identity.json"
    code = (
        "import os,threading;t=threading.Timer(15,lambda:os._exit(70));t.daemon=True;t.start();"
        "import json;from pathlib import Path;from research_swarm.service import ResearchService;"
        f"s=ResearchService(root=Path({str(service.root)!r}),owner_id='owner',client_id='client');"
        f"c=s._make_controller({started['run_id']!r},supervisor_id='s',lease_token='l',fencing_token=1);"
        "d={'candidate':c.provider._operator_candidate.snapshot(),'model':c.provider.requested_model,"
        "'strict':c.provider.require_mcp_ready,'context':s._configured_provider_context(),"
        "'diagnostic_filter':c.provider._base_env().get('RUST_LOG')};"
        f"Path({str(result_path)!r}).write_text(json.dumps(d))"
    )
    worker_script = tmp_path / "configuration_worker.py"
    worker_script.write_text(code, encoding="utf-8")
    worker_command = [sys.executable, str(worker_script)]
    diagnostic_filter = "off,xai_grok_pager::headless::mcp_init=warn"
    child_env = {**env, "PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(Path.cwd()),
                 "RUST_LOG": diagnostic_filter,
                 "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE": "", "RESEARCH_SWARM_TEST_MODE": "0"}
    child = None
    try:
        if os.name == "nt":
            arguments = service._windows_cim_create_arguments(worker_command, child_env,
                                                              current_directory=str(Path.cwd()))
            broker = service._windows_cim_create_broker_script(arguments)
            encoded = base64.b64encode(broker.encode("utf-16le")).decode("ascii")
            launched = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                      capture_output=True, text=True, timeout=20,
                                      creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        else:
            child = subprocess.Popen(worker_command, env=child_env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 20
        while not result_path.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert result_path.is_file(), "owned configuration worker must publish its identity"
        observed = json.loads(result_path.read_text())
        assert observed["candidate"] == load_grok_candidate(env).snapshot()
        assert observed["model"] == "grok-4.6" and observed["strict"] is True
        assert observed["context"]["provider_kind"] == "grok_cli_live"
        assert observed["context"]["test_mode"] is False
        assert observed["diagnostic_filter"] == diagnostic_filter
    finally:
        if child is not None:
            if child.poll() is None: child.terminate()
            child.wait(timeout=5)


@pytest.mark.parametrize("damage", ["binary_missing", "manifest_missing", "binary_drift", "manifest_drift"])
def test_terminal_archive_stays_readable_when_selected_runtime_is_unavailable(tmp_path, monkeypatch, damage):
    from tests.test_issue_213_finalize_idempotent import _running_result
    manifest, executable, body, env = candidate_files(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "archive"
    catalog = Catalog(root)
    service = ResearchService(root=root, owner_id="owner", client_id="codex",
                              catalog=catalog, launcher=lambda _: None)
    candidate = load_grok_candidate(env)
    create = catalog.create_run
    monkeypatch.setattr(catalog, "create_run", lambda *a, **kw: create(
        *a, **kw, provider_configuration=candidate.snapshot(),
    ))
    run, result, token = _running_result(catalog, service)
    service._finalize(run.run_id, "COMPLETED", result, token)
    active = create(request(), owner_id="owner", client_id="codex",
                    provider_configuration=candidate.snapshot())
    lease = catalog.acquire_lease(active.run_id, "fixture")
    catalog.update_run(active.run_id, state="RUNNING", owner_id="owner", client_id="codex",
                       fencing_token=lease.fencing_token)
    catalog.update_run(active.run_id, state="PAUSED", owner_id="owner", client_id="codex",
                       fencing_token=lease.fencing_token)
    target = executable if damage.startswith("binary") else manifest
    target.unlink() if damage.endswith("missing") else target.write_bytes(b"changed")
    reader = ResearchService(root=root, owner_id="owner", client_id="codex",
                             catalog=catalog, launcher=lambda _: None)
    assert reader.get_research(run.run_id)["state"] == "COMPLETED"
    assert any(row["run_id"] == run.run_id for row in reader.list_runs()["runs"])
    assert reader.read_artifact(run.run_id, "research-record-v1")["data_base64"]
    assert reader.verify_run(run.run_id)["valid"] is True
    with pytest.raises(ServiceError):
        reader.start_research(request(), idempotency_key="unavailable-start",
                              allow_controller_owned_topology=True)
    with pytest.raises(ServiceError):
        reader.resume_research(active.run_id, idempotency_key="unavailable-resume")
    with pytest.raises(ServiceError):
        reader._make_controller(active.run_id, supervisor_id="s", lease_token="l", fencing_token=1)
