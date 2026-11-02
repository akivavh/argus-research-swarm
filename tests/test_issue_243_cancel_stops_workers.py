"""Issue #243: cancel stops in-flight worker processes and seals CANCELLED.

Cancel must terminate the process tree of the worker this run started, record
that attempt as CANCELLED with the usage flushed before the cut, and reach
CANCELLED without waiting for the attempt to finish. ``get`` exposes
``cancel_requested``. A cancel-requested run with no live supervisor lease
seals on the next get or list and does not start workers.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.provider import (
    ProviderError,
    ProviderProcessCancelled,
    _run_with_process_tree_watchdog,
    _usage_from_terminal_output,
    physical_attempt_slug,
)
from research_swarm.service import ResearchService
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from tests.test_runtime_contract_policy import catalog_result, invocation


ROOT = Path(__file__).resolve().parents[1]
_USAGE = {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}


def _alive(pid: int) -> bool:
    """True only while the process is still running.

    OpenProcess succeeds for a process that has already exited when any handle
    remains. Exit code 259 is STILL_ACTIVE.
    """

    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


def _service(tmp_path: Path, launches: list[str]) -> ResearchService:
    ensure_minimal_roster_profile(tmp_path)
    return ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=Catalog(tmp_path),
        launcher=lambda run_id: launches.append(run_id),
        provider_factory=lambda: None,
    )


def _start(service: ResearchService, key: str) -> str:
    created = service.start_research(
        {
            "question": "q",
            "deliverable": "d",
            "usage_budget": {"max_total_tokens": 6_000_000},
        },
        idempotency_key=key,
        roster=minimal_qualified_roster(),
    )
    return str(created["run_id"])


def _sql(catalog: Catalog, run_id: str, **columns: object) -> None:
    assignments = ", ".join(f"{name}=?" for name in columns)
    with catalog._transaction() as connection:
        connection.execute(
            f"UPDATE runs SET {assignments} WHERE run_id=?",
            (*columns.values(), run_id),
        )


def test_docs_state_cancel_bounds_and_the_expired_lease_path() -> None:
    trouble = (ROOT / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    model = (ROOT / "docs" / "operating-model.md").read_text(encoding="utf-8")
    assert "only sets `cancel_requested=1`" not in trouble
    for text in (trouble, model):
        assert "cancel_requested" in text
        assert "30 seconds" in text
        assert "process tree" in text
        assert "does not start workers" in text


def test_get_and_cancel_expose_cancel_requested_and_expired_lease_seals_without_workers(
    tmp_path: Path,
) -> None:
    launches: list[str] = []
    service = _service(tmp_path, launches)
    run_id = _start(service, "issue-243-expire")
    launches.clear()
    _sql(
        service.catalog,
        run_id,
        state="RUNNING",
        cancel_requested=1,
        lease_owner="sup-dead",
        lease_token="expired-token",
        lease_expires_at="2000-01-01T00:00:00Z",
    )
    provider = service.catalog.archive(run_id).path / "provider" / "attempt-cut"
    provider.mkdir(parents=True)
    (provider / "stdout.json").write_text(
        json.dumps({"usage": dict(_USAGE)}),
        encoding="utf-8",
    )

    polled = service.get_research(run_id)

    assert launches == []
    assert polled["cancel_requested"] is True
    assert polled["state"] == "CANCELLED"
    receipt = service.catalog.archive(run_id).read_json("final/run-receipt.v1.json")
    assert receipt["state"] == "CANCELLED"
    assert receipt["usage_budget"]["actual"] == 7
    verified = service.verify_run(run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"


def test_live_lease_stays_running_and_still_exposes_cancel_requested(
    tmp_path: Path,
) -> None:
    launches: list[str] = []
    service = _service(tmp_path, launches)
    run_id = _start(service, "issue-243-live")
    launches.clear()
    _sql(
        service.catalog,
        run_id,
        state="RUNNING",
        cancel_requested=1,
        lease_owner="sup-live",
        lease_token="live-token",
        lease_expires_at="2999-01-01T00:00:00Z",
    )

    polled = service.get_research(run_id)
    listed = service.list_runs(limit=20)

    assert launches == []
    assert polled["state"] == "RUNNING"
    assert polled["cancel_requested"] is True
    match = next(row for row in listed["runs"] if row["run_id"] == run_id)
    assert match["state"] == "RUNNING"
    assert match["cancel_requested"] is True


def test_list_seals_expired_cancel_without_starting_workers(tmp_path: Path) -> None:
    launches: list[str] = []
    service = _service(tmp_path, launches)
    run_id = _start(service, "issue-243-list")
    launches.clear()
    cancelled = service.cancel_research(run_id, idempotency_key="issue-243-list-key")
    assert cancelled["cancel_requested"] is True
    _sql(
        service.catalog,
        run_id,
        state="RUNNING",
        lease_owner="sup-dead",
        lease_token="expired-token",
        lease_expires_at="2000-01-01T00:00:00Z",
    )

    listed = service.list_runs(limit=20)

    assert launches == []
    match = next(row for row in listed["runs"] if row["run_id"] == run_id)
    assert match["state"] == "CANCELLED"
    assert match["cancel_requested"] is True
    verified = service.verify_run(run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"


def test_cancel_watchdog_kills_only_that_pid_and_returns_flushed_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []

    class FakeProcess:
        pid = 24601
        returncode = None
        stdout = None
        stderr = None

        def __init__(self) -> None:
            self.calls = 0
            self.killed = False

        def poll(self) -> int | None:
            return 1 if self.killed else None

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            self.calls += 1
            if self.killed:
                return (json.dumps({"usage": dict(_USAGE)}), "")
            raise subprocess.TimeoutExpired(["py"], timeout or 1, output="partial-", stderr="")

        def kill(self) -> None:
            self.killed = True

    def popen(*_args: Any, **_kwargs: Any) -> FakeProcess:
        assert _kwargs["creationflags"] == 0x200
        process = FakeProcess()
        created.append(process)
        return process

    observed: dict[str, list[str]] = {}

    def fake_run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed["command"] = list(command)
        created[0].killed = True
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("research_swarm.provider.subprocess.Popen", popen)
    monkeypatch.setattr("research_swarm.provider.subprocess.run", fake_run)
    # Exercise Windows process-group behavior even on a POSIX test host.
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr("research_swarm.provider.os.name", "nt")

    def should_cancel() -> bool:
        return bool(created) and created[0].calls >= 1

    with pytest.raises(ProviderProcessCancelled) as captured:
        _run_with_process_tree_watchdog(
            ["python", "-c", "sleep"],
            cwd=None,
            env={},
            timeout=30,
            should_cancel=should_cancel,
        )

    assert observed["command"] == ["taskkill", "/PID", "24601", "/T", "/F"]
    assert "/IM" not in observed["command"]
    assert _usage_from_terminal_output(captured.value.stdout)["total_tokens"] == 7
    assert created[0].calls >= 1


def test_cancel_watchdog_leaves_an_unrelated_process_alive(tmp_path: Path) -> None:
    pidfile = tmp_path / "worker.pid"
    script = tmp_path / "worker.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "sys.stdout.write("
        + repr(json.dumps({"usage": dict(_USAGE)}) + "\n")
        + ")\n"
        "sys.stdout.flush()\n"
        f"pathlib.Path({str(pidfile)!r}).write_text(str(__import__('os').getpid()))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
    )
    started = time.monotonic()
    seen: dict[str, float] = {}
    try:
        def should_cancel() -> bool:
            if not pidfile.is_file():
                return False
            seen.setdefault("at", time.monotonic())
            return True

        with pytest.raises(ProviderProcessCancelled) as captured:
            _run_with_process_tree_watchdog(
                [sys.executable, str(script)],
                cwd=tmp_path,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                timeout=30,
                should_cancel=should_cancel,
            )
        finished = time.monotonic()
        # The worker sleeps 60s. Cancel must return well before that, and the
        # kill itself, once the flag is visible, must stay inside the tree
        # termination bound rather than the attempt timeout.
        assert finished - started < 25
        assert finished - seen["at"] < 10
        assert unrelated.poll() is None
        assert pidfile.is_file()
        assert _alive(int(pidfile.read_text(encoding="utf-8"))) is False
        assert _usage_from_terminal_output(captured.value.stdout)["total_tokens"] == 7
    finally:
        if unrelated.poll() is None:
            unrelated.kill()
            unrelated.wait(timeout=5)


def test_provider_records_cancelled_stdout_usage_without_retrying(
    tmp_path: Path,
) -> None:
    from research_swarm.provider import GrokCLIProvider

    calls: list[list[str]] = []

    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise ProviderProcessCancelled(
            stdout=json.dumps({"usage": dict(_USAGE)}),
            stderr="",
            termination="windows_taskkill_tree",
            drain="complete",
        )

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=lambda command, **_kwargs: catalog_result(command),
        timeout_seconds=30,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))

    assert captured.value.code == "RUN_CANCELLED"
    assert captured.value.ambiguous is False
    assert captured.value.details is not None
    assert captured.value.details["total_tokens"] == 7
    assert calls
    assert not any(len(command) > 1 and command[1] == "trace" for command in calls)
    attempt_dir = tmp_path / physical_attempt_slug("attempt:1")
    payload = json.loads((attempt_dir / "stdout.json").read_text(encoding="utf-8"))
    assert payload["usage"]["total_tokens"] == 7
    assert json.loads((attempt_dir / "terminal.json").read_text(encoding="utf-8"))["state"] == "cancelled"


class _CancelAwareProvider:
    def __init__(self, catalog: Catalog, pidfile: Path, started: threading.Event) -> None:
        self.catalog = catalog
        self.pidfile = pidfile
        self.started = started

    def reconcile(self, _session_id: str, *, trace_dir: Path | None = None) -> None:
        return None

    def invoke(self, invocation: Any) -> None:
        self.started.set()
        script = self.pidfile.with_suffix(".py")
        script.write_text(
            "import pathlib, sys, time\n"
            "sys.stdout.write("
            + repr(json.dumps({"usage": dict(_USAGE)}) + "\n")
            + ")\n"
            "sys.stdout.flush()\n"
            f"pathlib.Path({str(self.pidfile)!r}).write_text(str(__import__('os').getpid()))\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )

        def should_cancel() -> bool:
            record = self.catalog.get_run(invocation.run_id, "owner", "codex")
            return bool(record.cancel_requested)

        try:
            _run_with_process_tree_watchdog(
                [sys.executable, str(script)],
                cwd=script.parent,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
                timeout=30,
                should_cancel=should_cancel,
            )
        except ProviderProcessCancelled as exc:
            usage = _usage_from_terminal_output(exc.stdout or "")
            tokens = usage.get("total_tokens")
            if not isinstance(tokens, int):
                raise AssertionError(f"cancelled stdout had no usage: {exc.stdout!r}") from exc
            dest = Path(invocation.trace_dir) / physical_attempt_slug(invocation.attempt_id)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "stdout.json").write_text(
                json.dumps(
                    {
                        "stopReason": "cancelled",
                        "usage": {
                            "input_tokens": usage.get("input_tokens"),
                            "output_tokens": usage.get("output_tokens"),
                            "total_tokens": tokens,
                        },
                    }
                ),
                encoding="utf-8",
            )
            raise ProviderError(
                "RUN_CANCELLED",
                "operator cancel terminated the in-flight worker process tree",
                details={"total_tokens": tokens, "usage": usage},
            ) from exc
        raise AssertionError("in-flight worker finished instead of being cancelled")


def test_in_flight_cancel_seals_cancelled_attempt_and_usage(tmp_path: Path) -> None:
    ensure_minimal_roster_profile(tmp_path)
    catalog = Catalog(tmp_path)
    pidfile = tmp_path / "inflight.pid"
    started = threading.Event()
    provider = _CancelAwareProvider(catalog, pidfile, started)
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _run_id: None,
        provider_factory=lambda: provider,
    )
    run_id = _start(service, "issue-243-inflight")
    errors: list[BaseException] = []

    def supervise() -> None:
        try:
            service.supervise(run_id)
        except BaseException as exc:  # the thread must not swallow a failure
            errors.append(exc)

    thread = threading.Thread(target=supervise, name="issue-243-supervise")
    thread.start()
    try:
        assert started.wait(20)
        deadline = time.monotonic() + 15
        while not pidfile.is_file():
            assert time.monotonic() < deadline
            assert thread.is_alive() or errors
            time.sleep(0.05)
        time.sleep(0.2)
        service.cancel_research(run_id, idempotency_key="issue-243-inflight-key")
        thread.join(20)
        assert errors == []
        assert thread.is_alive() is False
        assert unrelated.poll() is None
        assert _alive(int(pidfile.read_text(encoding="utf-8"))) is False
        polled = service.get_research(run_id)
        assert polled["cancel_requested"] is True
        assert polled["state"] == "CANCELLED"
        sealed = catalog.archive(run_id).read_json("final/controller-result.v1.json")
        attempts = sealed.get("attempts") or []
        assert attempts
        assert all(row.get("status") == "CANCELLED" for row in attempts)
        receipt = catalog.archive(run_id).read_json("final/run-receipt.v1.json")
        assert receipt["state"] == "CANCELLED"
        assert receipt["usage_budget"]["actual"] == 7
        verified = service.verify_run(run_id)
        assert verified["valid"] is True
        assert verified["seal_digest_state"] == "MATCHED"
    finally:
        if thread.is_alive():
            service.cancel_research(run_id, idempotency_key="issue-243-inflight-key")
            thread.join(10)
        if unrelated.poll() is None:
            unrelated.kill()
            unrelated.wait(timeout=5)
