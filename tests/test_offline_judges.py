from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.offline_judges import (
    OfflineJudgeError,
    OfflineJudgeRunner,
    ProcessOutcome,
    create_offline_profile_judges,
    run_process_with_tree_watchdog,
    verify_offline_judge_receipt,
)


def blind_package() -> dict[str, Any]:
    unsigned: dict[str, Any] = {
        "schema_version": "specialist-profile-blind-package.v1",
        "profile_id_sha256": "1" * 64,
        "benchmark_pack_sha256": "2" * 64,
        "workload_ids": ["workload-a", "workload-b", "workload-c"],
        "entries": [],
    }
    for workload, arm in (
        ("a", "X"),
        ("a", "Y"),
        ("b", "X"),
        ("b", "Y"),
        ("c", "X"),
        ("c", "Y"),
    ):
        projection = {"summary": f"projection-{workload}-{arm}"}
        unsigned["entries"].append(
            {
                "workload_id": f"workload-{workload}",
                "blind_arm": arm,
                "projection": projection,
                "projection_sha256": sha256_bytes(canonical_json(projection)),
            }
        )
    return {**unsigned, "package_sha256": sha256_bytes(canonical_json(unsigned))}


def judge_result(judge_id: str, package: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "specialist-profile-blind-judge.v1",
        "judge_id": judge_id,
        "package_sha256": package["package_sha256"],
        "tools_used": [],
        "web_used": False,
        "rows": [
            {
                "workload_id": workload_id,
                "winner": "X" if index < 2 else "TIE",
                "material_contributions": (
                    ["Decision-changing limitation was surfaced."] if index < 2 else []
                ),
                "critical_unsupported_claims": [],
                "reason": "The comparison is supported by the blinded projection.",
            }
            for index, workload_id in enumerate(package["workload_ids"])
        ],
    }


class FakeProcesses:
    def __init__(self, package: dict[str, Any]) -> None:
        self.package = package
        self.calls: list[dict[str, Any]] = []
        self.codex_events: list[dict[str, Any]] | None = None
        self.claude_events: list[dict[str, Any]] | None = None
        self.timeout_client: str | None = None
        self.version_override: dict[str, str] = {}

    def __call__(
        self,
        command: list[str] | tuple[str, ...],
        *,
        cwd: Path,
        env: dict[str, str],
        stdin: bytes,
        timeout: int,
    ) -> ProcessOutcome:
        client = "codex" if "codex" in Path(command[0]).name else "claude"
        self.calls.append(
            {
                "client": client,
                "command": list(command),
                "cwd": cwd,
                "env": env,
                "stdin": stdin,
                "timeout": timeout,
            }
        )
        if list(command)[-1:] == ["--version"]:
            default = (
                "codex-cli 0.145.0\n"
                if client == "codex"
                else "2.1.220 (Claude Code)\n"
            )
            return ProcessOutcome(tuple(command), 0, self.version_override.get(client, default).encode(), b"")
        if client == "codex" and list(command)[1:] == ["debug", "models", "--bundled"]:
            catalog = {
                "models": [
                    {
                        "slug": "gpt-5.6-sol",
                        "priority": 1,
                        "visibility": "list",
                        "supported_in_api": True,
                    },
                    {
                        "slug": "gpt-5.6-terra",
                        "priority": 2,
                        "visibility": "list",
                        "supported_in_api": True,
                    },
                ]
            }
            return ProcessOutcome(tuple(command), 0, canonical_json(catalog), b"")
        if self.timeout_client == client:
            return ProcessOutcome(
                tuple(command),
                -1,
                b'{"type":"partial"}\n',
                b"watchdog",
                timed_out=True,
                process_tree_termination="test_tree_kill",
            )
        if client == "codex":
            events = self.codex_events or [
                {
                    "type": "thread.started",
                    "thread_id": "thread-1",
                    "model": "gpt-5.6-sol",
                },
                {"type": "turn.started"},
                {
                    "type": "item.completed",
                    "item": {
                        "id": "answer-1",
                        "type": "agent_message",
                        "text": json.dumps(
                            judge_result("codex-offline-judge", self.package)
                        ),
                    },
                },
                {"type": "turn.completed", "usage": {"output_tokens": 100}},
            ]
        else:
            events = self.claude_events or [
                {
                    "type": "system",
                    "subtype": "init",
                    "session_id": "claude-session",
                    "tools": [],
                    "model": "claude-fable-5-20260801",
                },
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "session_id": "claude-session",
                    "modelUsage": {"claude-fable-5-20260801": {"outputTokens": 100}},
                    "structured_output": judge_result(
                        "claude-offline-judge", self.package
                    ),
                },
            ]
        stdout = b"".join(canonical_json(event) + b"\n" for event in events)
        return ProcessOutcome(tuple(command), 0, stdout, b"")


def fake_executables(tmp_path: Path) -> dict[str, Path]:
    values = {}
    for name in ("codex", "claude"):
        path = tmp_path / f"{name}.exe"
        path.write_bytes(f"fixed-{name}-binary".encode())
        values[name] = path
    return values


def resolver(values: dict[str, Path]):
    return lambda name: values[name]


def test_factory_is_lazy_and_both_clients_archive_bound_pass_receipts(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    judges = create_offline_profile_judges(
        tmp_path / "stage" / "evidence" / "offline-judges",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    assert processes.calls == []

    codex = judges[0](package)
    claude = judges[1](package)
    assert codex["judge_id"] == "codex-offline-judge"
    assert claude["judge_id"] == "claude-offline-judge"
    assert len(processes.calls) == 5  # version/catalog preflights plus two inference calls

    for judge, model in zip(
        judges, ("gpt-5.6-sol", "claude-fable-5-20260801"), strict=True
    ):
        assert judge.last_receipt is not None
        receipt = judge.last_receipt
        assert receipt["status"] == "PASS"
        assert receipt["package_sha256"] == package["package_sha256"]
        assert receipt["observed_model"] == model
        assert receipt["tool_calls_observed"] == []
        assert receipt["tools_configured"] == []
        assert receipt["web_configured"] is False
        assert receipt["host_retry_performed"] is False
        assert receipt["fallback_configured"] is False
        assert receipt["tool_observation_complete"] is True
        assert receipt["inference_process_count"] == 1
        assert receipt["workspace_empty_after"] is True
        assert judge.last_receipt_path is not None
        assert json.loads(judge.last_receipt_path.read_text(encoding="utf-8")) == receipt
        assert verify_offline_judge_receipt(
            judge.last_receipt_path,
            expected_judge_id=judge.judge_id,
            expected_package_sha256=package["package_sha256"],
        ) == receipt
        invocation = judge.last_receipt_path.parent
        assert (invocation / "blind-package.raw.json").read_bytes() == canonical_json(package) + b"\n"
        assert (invocation / "stdin.raw.txt").read_bytes().endswith(canonical_json(package) + b"\n")
        assert (invocation / "stdout.raw.jsonl").is_file()
        assert (invocation / "stderr.raw.txt").is_file()
        assert (invocation / "command.v1.json").is_file()
        assert (invocation / "result.raw.json").is_file()


def test_codex_command_is_ephemeral_sterile_read_only_and_schema_bound(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    judge(package)
    inference = processes.calls[2]
    command = inference["command"]
    for flag in (
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--strict-config",
        "--json",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--output-schema",
    ):
        assert flag in command
    assert command[:4] == [str(binaries["codex"]), "-a", "never", "exec"]
    assert "mcp_servers={}" in command
    assert "features.plugins=false" in command
    assert "features.hooks=false" in command
    assert "features.browser_use=false" in command
    assert "features.multi_agent=false" in command
    assert "--search" not in command
    assert command[command.index("--model") + 1] == "gpt-5.6-sol"
    assert command[-1] == "-"
    assert inference["cwd"].is_dir() and not any(inference["cwd"].iterdir())
    assert canonical_json(package) in inference["stdin"]


def test_claude_command_disables_tools_state_chrome_mcp_and_fallback(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "claude-offline-judge",
        "claude",
        tmp_path / "evidence",
        "claude",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    judge(package)
    command = processes.calls[1]["command"]
    for flag in (
        "--safe-mode",
        "--no-session-persistence",
        "--no-chrome",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--json-schema",
        "--verbose",
    ):
        assert flag in command
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--model") + 1] == "fable"
    assert command[command.index("--effort") + 1] == "high"
    assert command[command.index("--output-format") + 1] == "stream-json"
    assert command[command.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert "--fallback-model" not in command


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_transport_tool_use_blocks_and_is_sealed_without_retry(
    tmp_path: Path, client: str
) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    if client == "codex":
        processes.codex_events = [
            {"type": "thread.started", "model": "gpt-5.6-sol"},
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "Get-ChildItem"},
            },
            {"type": "turn.completed"},
        ]
        judge_id = "codex-offline-judge"
    else:
        processes.claude_events = [
            {
                "type": "assistant",
                "message": {
                    "model": "claude-fable-5-20260801",
                    "content": [{"type": "tool_use", "name": "Read", "input": {}}],
                },
            },
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "modelUsage": {"claude-fable-5-20260801": {}},
                "structured_output": judge_result("claude-offline-judge", package),
            },
        ]
        judge_id = "claude-offline-judge"
    judge = OfflineJudgeRunner(
        judge_id,
        client,
        tmp_path / "evidence",
        client,
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_TOOL_USE_OBSERVED"):
        judge(package)
    assert len(processes.calls) == (3 if client == "codex" else 2)
    assert judge.last_receipt is not None
    assert judge.last_receipt["status"] == "BLOCKED"
    assert judge.last_receipt["failure_code"] == "OFFLINE_JUDGE_TOOL_USE_OBSERVED"
    assert judge.last_receipt["tool_calls_observed"] == (
        ["command_execution"] if client == "codex" else ["Read"]
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_RETRY_FORBIDDEN"):
        judge(package)
    assert len(processes.calls) == (3 if client == "codex" else 2)


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_missing_or_alias_only_model_identity_blocks(tmp_path: Path, client: str) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    if client == "codex":
        processes.codex_events = [
            {"type": "thread.started", "model": "auto"},
            {
                "type": "item.completed",
                "item": {
                    "type": "agent_message",
                    "text": json.dumps(judge_result("codex-offline-judge", package)),
                },
            },
            {"type": "turn.completed"},
        ]
        judge_id = "codex-offline-judge"
    else:
        processes.claude_events = [
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "modelUsage": {"fable": {}},
                "structured_output": judge_result("claude-offline-judge", package),
            }
        ]
        judge_id = "claude-offline-judge"
    judge = OfflineJudgeRunner(
        judge_id,
        client,
        tmp_path / "evidence",
        client,
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    expected_code = (
        "OFFLINE_JUDGE_MODEL_MISMATCH"
        if client == "codex"
        else "OFFLINE_JUDGE_MODEL_UNRESOLVED"
    )
    with pytest.raises(OfflineJudgeError, match=expected_code):
        judge(package)
    assert judge.last_receipt is not None
    assert judge.last_receipt["observed_model"] is None
    assert judge.last_receipt["status"] == "BLOCKED"


def test_exact_cli_version_is_required_before_inference(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    processes.version_override["codex"] = "codex-cli 0.146.0\n"
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_VERSION_MISMATCH"):
        judge(package)
    assert len(processes.calls) == 1
    assert judge.last_receipt is not None
    assert judge.last_receipt["status"] == "BLOCKED"


def test_timeout_archives_partial_bytes_tree_termination_and_never_retries(
    tmp_path: Path,
) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    processes.timeout_client = "codex"
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        timeout_seconds=77,
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_TIMEOUT"):
        judge(package)
    assert len(processes.calls) == 3
    assert processes.calls[2]["timeout"] == 77
    assert judge.last_receipt is not None
    assert judge.last_receipt["process_tree_termination"] == "test_tree_kill"
    assert judge.last_receipt["host_retry_performed"] is False
    assert judge.last_receipt["inference_process_count"] == 1
    assert judge.last_receipt["tool_observation_complete"] is False
    assert judge.last_receipt_path is not None
    assert (judge.last_receipt_path.parent / "stdout.raw.jsonl").read_bytes() == b'{"type":"partial"}\n'
    assert (judge.last_receipt_path.parent / "stderr.raw.txt").read_bytes() == b"watchdog"


def test_bad_package_hash_fails_before_resolving_or_starting_a_client(tmp_path: Path) -> None:
    package = blind_package()
    package["entries"][0]["projection"]["summary"] = "tampered"
    processes = FakeProcesses(package)
    called = False

    def should_not_resolve(_: str) -> Path:
        nonlocal called
        called = True
        raise AssertionError("resolver must not be reached")

    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        process_runner=processes,
        executable_resolver=should_not_resolve,
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_PACKAGE_HASH_MISMATCH"):
        judge(package)
    assert called is False
    assert processes.calls == []


def test_schema_rejects_duplicate_workload_rows_and_seals_failure(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    invalid = judge_result("codex-offline-judge", package)
    invalid["rows"][2]["workload_id"] = "workload-a"
    processes.codex_events = [
        {"type": "thread.started", "model": "gpt-5.6-sol"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": json.dumps(invalid)},
        },
        {"type": "turn.completed"},
    ]
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_OUTPUT_SCHEMA_MISMATCH"):
        judge(package)
    assert judge.last_receipt is not None
    assert judge.last_receipt["observed_model"] == "gpt-5.6-sol"
    assert judge.last_receipt["status"] == "BLOCKED"


def test_watchdog_returns_exact_partial_bytes_after_tree_kill(monkeypatch, tmp_path: Path) -> None:
    class FakePopen:
        pid = 4321
        returncode = -9

        def __init__(self, *args, **kwargs) -> None:
            self.calls = 0

        def communicate(self, input=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(
                    ["judge"], timeout, output=b"before-", stderr=b"error-"
                )
            return b"after", b"tail"

        def poll(self):
            return None

    monkeypatch.setattr("research_swarm.offline_judges.subprocess.Popen", FakePopen)
    monkeypatch.setattr(
        "research_swarm.offline_judges._terminate_process_tree", lambda process: "tree-killed"
    )
    outcome = run_process_with_tree_watchdog(
        ["judge"], cwd=tmp_path, env={}, stdin=b"input", timeout=1
    )
    assert outcome.timed_out is True
    assert outcome.stdout == b"before-after"
    assert outcome.stderr == b"error-tail"
    assert outcome.process_tree_termination == "tree-killed"


def test_receipt_readback_rejects_tampered_raw_transport(tmp_path: Path) -> None:
    package = blind_package()
    processes = FakeProcesses(package)
    binaries = fake_executables(tmp_path)
    judge = OfflineJudgeRunner(
        "codex-offline-judge",
        "codex",
        tmp_path / "evidence",
        "codex",
        process_runner=processes,
        executable_resolver=resolver(binaries),
    )
    judge(package)
    assert judge.last_receipt_path is not None
    stdout = judge.last_receipt_path.parent / "stdout.raw.jsonl"
    stdout.write_bytes(stdout.read_bytes() + b"{}\n")
    with pytest.raises(OfflineJudgeError, match="OFFLINE_JUDGE_ARTIFACT_HASH_MISMATCH"):
        verify_offline_judge_receipt(judge.last_receipt_path)
