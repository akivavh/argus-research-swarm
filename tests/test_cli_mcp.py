from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any, Iterator

import pytest

from research_swarm.cli import main
from research_swarm.mcp_server import create_server
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from research_swarm.models import (
    Capability,
    specialist_profile_content_sha256,
)
from research_swarm.profiles import ProfileRegistry
from research_swarm.roster import (
    ROSTER_CLIENT_KINDS,
    ROSTER_MEMBER_CLIENT_FIELDS,
    ROSTER_TOPOLOGIES,
    build_roster,
    derive_lens_origin,
)
from research_swarm.service import ServiceError
from research_swarm.catalog import Catalog, capacity_benchmark_pack_sha256
from research_swarm.service import ResearchService
from research_swarm.provider import (
    ScriptedProvider,
    _build_prompt,
    _web_v2_method_overlay,
)
from research_swarm.provider import ProviderArtifact
from tests.test_specialist_profiles import (
    profile as candidate_profile,
)


def _wire_test_entrypoint() -> tuple[str, list[str]]:
    """Resolve a local entrypoint that loads the package under test.

    Prefer ``python -m research_swarm`` so a stale global/console script cannot
    shadow dirty-tree MCP tools. RESEARCH_SWARM_TEST_ENTRYPOINT still overrides
    with a direct executable that already accepts ``mcp`` as argv[1].

    ``sys.executable`` is used unresolved. On POSIX a virtual environment's
    ``bin/python`` is a symlink to the base interpreter, so resolving it hands
    the child an interpreter outside the environment, without the runtime's
    declared dependencies. On Windows that link is a real file, which is why
    the difference was invisible there.
    """

    override = os.environ.get("RESEARCH_SWARM_TEST_ENTRYPOINT")
    if override:
        candidate = Path(override).resolve()
        if not candidate.is_file():
            raise AssertionError(
                f"RESEARCH_SWARM_TEST_ENTRYPOINT does not name a file: {candidate}"
            )
        return str(candidate), []
    return sys.executable, ["-m", "research_swarm"]


@contextlib.contextmanager
def _mcp_server_stderr() -> Iterator[IO[str]]:
    """Capture the stdio server's stderr and attach it to any failure.

    ``stdio_client`` reports a server that died during startup only as
    ``Connection closed``; without the child's stderr the cause is invisible in
    a CI log.
    """

    with tempfile.TemporaryFile(mode="w+") as errors:
        try:
            yield errors
        except BaseException as exc:
            errors.seek(0)
            captured = errors.read().strip()
            exc.add_note("MCP server stderr:" + os.linesep + (captured or "(empty)"))
            raise


def test_wire_entrypoint_stays_inside_the_active_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The spawned MCP server must see the runtime's declared dependencies.

    ``_wire_test_entrypoint`` used to resolve ``sys.executable``. On POSIX that
    follows ``.venv/bin/python`` to the base interpreter, so the child started
    outside the environment and died at import with
    ``ModuleNotFoundError: No module named 'jsonschema'``; ``stdio_client``
    reported only ``Connection closed``. Refs #139.
    """

    monkeypatch.delenv("RESEARCH_SWARM_TEST_ENTRYPOINT", raising=False)
    executable, entry_prefix = _wire_test_entrypoint()
    assert entry_prefix == ["-m", "research_swarm"]
    probe = subprocess.run(
        [executable, "-c", "import sys, jsonschema; print(sys.prefix)"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == sys.prefix


def _input_gate_output() -> dict[str, Any]:
    return {
        "summary": "Authorized access is required before the next retrieval.",
        "sources": [],
        "claims": [],
        "branch_proposals": [],
        "gaps": [
            {
                "gap_id": "owner-access",
                "claim_id": None,
                "source_ids": [],
                "cause": "The next source requires owner authorization.",
                "exact_action": "Confirm whether the source may be pursued.",
                "decision_change": "The source could resolve the current unknown.",
                "actionable": True,
            }
        ],
        "coverage": [],
        "stop_reason": "Wait for the bounded owner response.",
    }


def _prepare_input_gate(
    root: Path,
    catalog: Catalog,
    *,
    visibility: str = "shared",
) -> tuple[str, str]:
    service = ResearchService(
        root=root,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider([_input_gate_output()]),
    )
    # The input-bind/resume protocol is LEGACY_DYNAMIC. CLIENT_SELECTED
    # SINGLE/BATCHES/PANEL finish with notes (ADR-0040) and never wait.
    record = catalog.start_run(
        {"question": "q", "deliverable": "d", "visibility": visibility, "search_plan": {"default": "web_first"}},
        owner_id="same-owner",
        client_id="cursor",
        idempotency_key=f"prepare-{visibility}",
    )
    service.supervise(record.run_id)
    waiting = service.get_research(record.run_id)
    assert waiting["state"] == "WAITING_FOR_INPUT"
    request_id = waiting["input_required"][0]["request_id"]
    return record.run_id, request_id


class FakeService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _call(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((name, args, kwargs))
        return {"operation": name, "run_id": args[0] if args and isinstance(args[0], str) else "rs_test"}

    def capabilities(self) -> dict[str, Any]:
        return {"model": "grok-4.6", "modes": ["AUTO", "SINGLE", "BATCH", "PANEL"]}

    def start_research(self, request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("start_research", (request,), kwargs))
        return {"run_id": "rs_test", "state": "QUEUED", "poll_after_ms": 1000}

    def get_research(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("get_research", *args, **kwargs)

    def provide_research_input(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("provide_research_input", *args, **kwargs)

    def resume_research(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("resume_research", *args, **kwargs)

    def continue_research(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("continue_research", *args, **kwargs)

    def cancel_research(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("cancel_research", *args, **kwargs)

    def list_profiles(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"profiles": [], "count": 0, "guidance": "", "dropped": []}

    def list_presets(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"presets": [], "count": 0, "guidance": "", "dropped": []}

    def get_preset(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("get_preset", *args, **kwargs)

    def list_runs(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"runs": [], "warnings": []}

    def search_evidence(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"query": "", "matches": [], "warnings": []}

    def list_artifacts(self, run_id: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "artifacts": [
                {
                    "artifact_id": "a1",
                    "uri": f"research://runs/{run_id}/artifacts/a1",
                }
            ],
        }

    def read_artifact(
        self,
        run_id: str,
        artifact_id: str,
        **_: Any,
    ) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "artifact_id": artifact_id,
            "uri": f"research://runs/{run_id}/artifacts/{artifact_id}",
            "data_base64": base64.b64encode(b"retained bytes").decode("ascii"),
        }

    def verify_run(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("verify_run", *args, **kwargs)

    def supervise(self, run_id: str) -> None:
        self.calls.append(("supervise", (run_id,), {}))


def test_cli_start_is_json_only_and_forwards_idempotency(capsys: pytest.CaptureFixture[str]) -> None:
    service = FakeService()
    roster = minimal_qualified_roster()
    code = main(
        [
            "start",
            "--question",
            "What changed?",
            "--idempotency-key",
            "key-1",
            "--roster",
            json.dumps(roster),
        ],
        service=service,  # type: ignore[arg-type]
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "poll_after_ms": 1000,
        "run_id": "rs_test",
        "state": "QUEUED",
    }
    name, (request,), kwargs = service.calls[0]
    assert name == "start_research"
    assert request["question"] == "What changed?"
    assert request["mode"] == "AUTO"
    assert kwargs == {"idempotency_key": "key-1", "roster": roster}


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"], service=FakeService())  # type: ignore[arg-type]
    assert exc.value.code == 0
    assert capsys.readouterr().out == "research-swarm 0.1.0\n"


def test_cli_errors_are_machine_readable(capsys: pytest.CaptureFixture[str]) -> None:
    class Failing(FakeService):
        def get_research(self, *_: Any, **__: Any) -> dict[str, Any]:
            raise ServiceError("RUN_NOT_FOUND", "unknown run")

    assert main(["get", "rs_missing"], service=Failing()) == 2  # type: ignore[arg-type]
    error = json.loads(capsys.readouterr().out)["error"]
    assert error == {"code": "RUN_NOT_FOUND", "message": "unknown run"}


def _cli_u2_receipt(
    path: Path,
    *,
    executable_path: Path,
    wheel_sha256: str = "a" * 64,
    status: str = "PASS",
) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "universal-interface-archive-validation.v1",
                "gate": "UNIVERSAL_INTERFACE_ARCHIVE_PASS",
                "status": status,
                "validation_id": "cli-u2-controlled-fixture",
                "installed_distribution": {
                    "runtime_version": "0.1.0",
                    "wheel_sha256": wheel_sha256,
                    "executable_path": str(executable_path.resolve()),
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return path


def _cli_client_configs(tmp_path: Path) -> dict[str, list[Path]]:
    configs: dict[str, list[Path]] = {
        "cursor": [tmp_path / "cursor-default.yaml", tmp_path / "cursor-lab.yaml"],
        "codex": [tmp_path / "codex.toml"],
        "claude-desktop": [tmp_path / "claude-desktop.json"],
    }
    for client_id, paths in configs.items():
        for index, path in enumerate(paths):
            path.write_text(f"client={client_id}\nindex={index}\n", encoding="utf-8")
    return configs


def _cli_config_arguments(configs: dict[str, list[Path]]) -> list[str]:
    arguments: list[str] = []
    for client_id, paths in configs.items():
        for path in paths:
            arguments.extend(["--client-config", f"{client_id}={path}"])
    return arguments


def test_interface_verification_status_is_read_only_when_marker_is_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "archive-does-not-exist"

    assert main(["--root", str(root), "interface-verification", "status"]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "content_sha256": None,
        "marker_path": str(
            root.resolve()
            / "verification"
            / "universal-interface-archive-pass.v1.json"
        ),
        "reasons": ["MARKER_NOT_FOUND"],
        "status": "NOT_VERIFIED",
        "verified": False,
    }
    assert root.exists() is False


def test_interface_verification_attest_binds_repeated_configs_and_reads_back(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "archive"
    root.mkdir()
    executable = tmp_path / "research-swarm.exe"
    executable.write_bytes(b"controlled entrypoint fixture\n")
    receipt = _cli_u2_receipt(
        tmp_path / "u2-receipt.json",
        executable_path=executable,
    )
    configs = _cli_client_configs(tmp_path)
    arguments = [
        "--root",
        str(root),
        "interface-verification",
        "attest",
        "--receipt",
        f"@{receipt}",
        "--wheel-sha256",
        "a" * 64,
        *_cli_config_arguments(configs),
    ]

    assert main(arguments) == 0
    attested = json.loads(capsys.readouterr().out)
    assert attested["operation"] == "attest"
    assert attested["schema_version"] == "universal-interface-archive-pass-marker.v1"
    assert attested["verification"]["verified"] is True
    assert attested["verification"]["status"] == "CLIENT_VERIFIED_LOCAL_U2"

    marker_path = Path(attested["verification"]["marker_path"])
    marker_before_status = marker_path.read_bytes()
    marker = json.loads(marker_before_status)
    assert len(marker["client_config_fingerprints"]["cursor"]) == 2
    assert marker["runtime"]["wheel_sha256"] == "a" * 64

    assert main(["--root", str(root), "interface-verification", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["verified"] is True
    assert status["content_sha256"] == attested["content_sha256"]
    assert marker_path.read_bytes() == marker_before_status

    configs["codex"][0].write_text("client=codex\ntampered=true\n", encoding="utf-8")
    assert main(["--root", str(root), "interface-verification", "status"]) == 0
    stale = json.loads(capsys.readouterr().out)
    assert stale["verified"] is False
    assert stale["status"] == "STALE"
    assert marker_path.read_bytes() == marker_before_status


def test_interface_verification_attest_rejects_nonpass_receipt_and_missing_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configs = _cli_client_configs(tmp_path)
    root_nonpass = tmp_path / "archive-nonpass"
    root_nonpass.mkdir()
    executable = tmp_path / "research-swarm.exe"
    executable.write_bytes(b"controlled entrypoint fixture\n")
    nonpass = _cli_u2_receipt(
        tmp_path / "u2-nonpass.json",
        executable_path=executable,
        wheel_sha256="b" * 64,
        status="NOT_RUN",
    )

    assert main(
        [
            "--root",
            str(root_nonpass),
            "interface-verification",
            "attest",
            "--receipt",
            f"@{nonpass}",
            "--wheel-sha256",
            "b" * 64,
            *_cli_config_arguments(configs),
        ]
    ) == 2
    nonpass_error = json.loads(capsys.readouterr().out)["error"]
    assert nonpass_error["code"] == "INTERFACE_VERIFICATION_FAILED"
    assert "UNIVERSAL_INTERFACE_ARCHIVE_PASS" in nonpass_error["message"]
    assert not (root_nonpass / "verification").exists()

    root_missing = tmp_path / "archive-missing-config"
    root_missing.mkdir()
    receipt = _cli_u2_receipt(
        tmp_path / "u2-pass.json",
        executable_path=executable,
        wheel_sha256="c" * 64,
    )
    configs["claude-desktop"][0].unlink()
    assert main(
        [
            "--root",
            str(root_missing),
            "interface-verification",
            "attest",
            "--receipt",
            f"@{receipt}",
            "--wheel-sha256",
            "c" * 64,
            *_cli_config_arguments(configs),
        ]
    ) == 2
    missing_error = json.loads(capsys.readouterr().out)["error"]
    assert missing_error["code"] == "INTERFACE_VERIFICATION_FAILED"
    assert "missing" in missing_error["message"].lower()
    assert not (root_missing / "verification").exists()

    # The administrator cannot pair a reviewed receipt with a different wheel.
    configs["claude-desktop"] = [tmp_path / "claude-desktop-restored.json"]
    configs["claude-desktop"][0].write_text("client=claude-desktop\n", encoding="utf-8")
    root_mismatch = tmp_path / "archive-wheel-mismatch"
    root_mismatch.mkdir()
    mismatch_receipt = _cli_u2_receipt(
        tmp_path / "u2-wheel-mismatch.json",
        executable_path=executable,
        wheel_sha256="d" * 64,
    )
    assert main(
        [
            "--root",
            str(root_mismatch),
            "interface-verification",
            "attest",
            "--receipt",
            f"@{mismatch_receipt}",
            "--wheel-sha256",
            "e" * 64,
            *_cli_config_arguments(configs),
        ]
    ) == 2
    mismatch_error = json.loads(capsys.readouterr().out)["error"]
    assert mismatch_error["code"] == "INTERFACE_VERIFICATION_FAILED"
    assert "does not match --wheel-sha256" in mismatch_error["message"]
    assert not (root_mismatch / "verification").exists()


def _admin_profile(
    *,
    version: str = "1.0.0",
    upstream_sha256: str | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": "cli-systematic-reviewer",
        "version": version,
        "content_sha256": "",
        "domain": "scientific literature",
        "capability": "SCIENTIFIC_METHOD",
        "mission": "Audit study methods against a reproducible checklist.",
        "verifiable_deliverables": ["A bounded method assessment."],
        "method_checklist": ["Separate association from causation."],
        "source_hierarchy": ["Primary study before commentary."],
        "limits": ["Do not infer missing methods."],
        "contraindications": ["No primary study is available."],
        "stop_rules": ["No novel primary-source action remains."],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": [],
        "output_schema": {"type": "object"},
        "provenance": {
            "origin": "explicit CLI fixture",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": upstream_sha256,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {},
            "known_failures": [],
            "decision_reason": "Method snapshot.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


def _write_profile(path: Path, snapshot: dict[str, Any]) -> str:
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return "@" + str(path)


def test_profile_admin_cli_register_list_get_and_replay_are_json_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "runtime"
    snapshot = _admin_profile()
    reference = _write_profile(tmp_path / "candidate.json", snapshot)
    for _ in range(2):
        assert main(["--root", str(root), "profiles", "register", "--snapshot", reference]) == 0
        captured = capsys.readouterr()
        assert captured.err == ""
        assert json.loads(captured.out)["profile"] == snapshot

    assert main(
        [
            "--root",
            str(root),
            "profiles",
            "list",
            "--capability",
            "SCIENTIFIC_METHOD",
        ]
    ) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed == {"profiles": [snapshot]}
    assert main(
        [
            "--root",
            str(root),
            "profiles",
            "get",
            snapshot["profile_id"],
            "--version",
            snapshot["version"],
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out) == {"profile": snapshot}
    assert (root / "profile-registry" / "profiles").is_dir()


def test_profile_admin_cli_import_requires_explicit_source_and_candidate_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "runtime"
    source = tmp_path / "upstream.md"
    raw = b"explicit candidate source; no network was used"
    source.write_bytes(raw)
    snapshot = _admin_profile(upstream_sha256=hashlib.sha256(raw).hexdigest())
    reference = _write_profile(tmp_path / "import.json", snapshot)
    assert main(
        [
            "--root",
            str(root),
            "profiles",
            "import-candidate",
            "--source",
            str(source),
            "--snapshot",
            reference,
        ]
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["operation"] == "import-candidate"
    assert result["profile"] == snapshot
    assert result["source"] == {
        "path": str(source.resolve()),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
    }
    # Replay is idempotent and does not create another imported object.
    assert main(
        [
            "--root",
            str(root),
            "profiles",
            "import-candidate",
            "--source",
            str(source),
            "--snapshot",
            reference,
        ]
    ) == 0
    capsys.readouterr()
    assert len(list((root / "profile-registry" / "imports").glob("candidate-*.bin"))) == 1

    replayed = _admin_profile(
        version="2.0.0",
        upstream_sha256=hashlib.sha256(raw).hexdigest(),
    )
    replayed["qualification_state"] = "CANDIDATE"
    replayed["content_sha256"] = specialist_profile_content_sha256(replayed)
    replayed_ref = _write_profile(tmp_path / "historical-state-import.json", replayed)
    assert main(
        [
            "--root",
            str(root),
            "profiles",
            "import-candidate",
            "--source",
            str(source),
            "--snapshot",
            replayed_ref,
        ]
    ) == 0
    imported = json.loads(capsys.readouterr().out)["profile"]
    assert "qualification_state" not in imported


def test_profile_admin_cli_lifecycle_is_explicit_and_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "runtime"
    candidate = candidate_profile(profile_id="cli-systematic-reviewer")
    candidate_ref = _write_profile(tmp_path / "candidate.json", candidate)
    assert main(["--root", str(root), "profiles", "register", "--snapshot", candidate_ref]) == 0
    capsys.readouterr()

    historical = _admin_profile(version="9.0.0")
    historical["qualification_state"] = "QUALIFIED"
    historical["content_sha256"] = specialist_profile_content_sha256(historical)
    historical_ref = _write_profile(tmp_path / "historical-state.json", historical)
    assert main(
        ["--root", str(root), "profiles", "register", "--snapshot", historical_ref]
    ) == 0
    stored = json.loads(capsys.readouterr().out)["profile"]
    assert "qualification_state" not in stored

    adapted = candidate_profile(profile_id="cli-systematic-reviewer", version="1.0.1")
    adapted["mission"] = "Audit an adapted method against a reproducible checklist."
    adapted["content_sha256"] = specialist_profile_content_sha256(adapted)
    adapted_ref = _write_profile(tmp_path / "adapt.json", adapted)
    assert main(
        [
            "--root", str(root), "profiles", "adapt", candidate["profile_id"], "1.0.0",
            "--snapshot", adapted_ref,
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["profile"] == adapted

    for gone in ("qualify", "prefer", "retire"):
        with pytest.raises(SystemExit) as captured:
            main(["--root", str(root), "profiles", gone])
        assert captured.value.code == 2

    assert main(
        ["--root", str(root), "profiles", "register", "--snapshot", json.dumps(candidate)]
    ) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == (
        "PROFILE_SNAPSHOT_FILE_REQUIRED"
    )


def _cli_capacity_pack() -> dict[str, Any]:
    value = {
        "schema_version": "capacity-benchmark-pack.v1",
        "pack_id": "cli-capacity",
        "version": "1",
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "workloads": [
            {
                "workload_id": f"work-{index}",
                "question": f"Find the official CLI capacity fixture {index}.",
                "deliverable": "A source-first answer with explicit gaps.",
                "capability": "SOURCE_TRACE",
                "objective": f"Trace CLI fixture {index} to primary material.",
            }
            for index in range(8)
        ],
        "config": {
            "tool_contract": {
                "version": "web-tools.v1",
                "allowed_tools": ["WebSearch", "WebFetch"],
            },
            "reasoning_effort": "provider_default",
            "subagents": False,
        },
        "pack_sha256": "",
    }
    value["pack_sha256"] = capacity_benchmark_pack_sha256(value)
    return value


def _cli_capacity_result(level: int, pack: dict[str, Any]) -> dict[str, Any]:
    config_hash = hashlib.sha256(
        json.dumps(pack["config"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    workloads_hash = hashlib.sha256(
        json.dumps(pack["workloads"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "concurrency": level,
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "resolved_model": "grok-4.6",
        "observed_backend_model": "grok-4.6-build",
        "config_sha256": config_hash,
        "workloads_sha256": workloads_hash,
        "errors": [],
        "rate_limits": 0,
        "trace_integrity": True,
        "latency_ms": [10 + index for index in range(level)],
        "receipts": [
            {
                "session_id": f"session-{level}-{index}",
                "provider": "grok-cli",
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6",
                "observed_backend_model": "grok-4.6-build",
            }
            for index in range(level)
        ],
        "traces": [
            {
                "session_id": f"session-{level}-{index}",
                "sha256": f"{index + 1:064x}",
                "integrity_valid": True,
            }
            for index in range(level)
        ],
    }


def test_capacity_benchmark_cli_discovers_runner_without_confirmation_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    discoveries: list[Path | None] = []

    def no_runner(*, root: Path | None = None):
        discoveries.append(root)
        return None

    monkeypatch.setattr("research_swarm.cli._configured_capacity_runner", no_runner)
    pack_path = tmp_path / "pack.json"
    pack_path.write_text(json.dumps(_cli_capacity_pack()), encoding="utf-8")
    assert main(["benchmark-capacity", "--benchmark-pack", str(pack_path)]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "LIVE_RUNNER_NOT_CONFIGURED"
    assert discoveries == [None]
    # --execute-live remains accepted for script compatibility.
    assert main(
        [
            "benchmark-capacity",
            "--benchmark-pack",
            str(pack_path),
            "--execute-live",
        ]
    ) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "LIVE_RUNNER_NOT_CONFIGURED"
    assert discoveries == [None, None]


def test_capacity_benchmark_cli_auto_discovers_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pack_path = tmp_path / "pack.json"
    pack_path.write_text(json.dumps(_cli_capacity_pack()), encoding="utf-8")
    catalog = Catalog(tmp_path / "store")
    discovered: list[Path | None] = []
    levels: list[int] = []

    def discover(*, root: Path | None = None):
        discovered.append(root)

        def runner(level: int, pack: dict[str, Any]) -> dict[str, Any]:
            levels.append(level)
            return _cli_capacity_result(level, pack)

        return runner

    monkeypatch.setattr("research_swarm.cli._configured_capacity_runner", discover)
    assert main(
        [
            "--root",
            str(tmp_path / "explicit-root"),
            "benchmark-capacity",
            "--benchmark-pack",
            str(pack_path),
        ],
        capacity_catalog=catalog,
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert discovered == [tmp_path / "explicit-root"]
    assert levels == [1, 2, 4, 8]
    assert result["chosen_max_concurrency"] == 8


def test_capacity_benchmark_cli_uses_injected_admin_runner_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pack_path = tmp_path / "pack.json"
    pack_path.write_text(json.dumps(_cli_capacity_pack()), encoding="utf-8")
    catalog = Catalog(tmp_path / "store")
    calls: list[int] = []

    def runner(level: int, pack: dict[str, Any]) -> dict[str, Any]:
        calls.append(level)
        return _cli_capacity_result(level, pack)

    code = main(
        [
            "benchmark-capacity",
            "--benchmark-pack",
            str(pack_path),
        ],
        capacity_runner=runner,
        capacity_catalog=catalog,
    )
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert calls == [1, 2, 4, 8]
    assert result["status"] == "CALIBRATED"
    assert result["chosen_max_concurrency"] == 8


def test_internal_cli_indexes_and_verifies_external_archive_without_copying(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    external = tmp_path / "legacy"
    external.mkdir()
    (external / "run.json").write_text('{"state":"COMPLETED"}', encoding="utf-8")
    root = tmp_path / "runtime"
    monkeypatch.setenv("RESEARCH_SWARM_EXTERNAL_ROOTS", str(external))
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="migration-cli",
        launcher=lambda _: None,
    )

    assert main(
        [
            "_index-external",
            str(external),
            "--sensitivity-manifest",
            '{"run.json":"internal"}',
            "--idempotency-key",
            "legacy-index-1",
        ],
        service=service,
    ) == 0
    indexed = json.loads(capsys.readouterr().out)
    assert indexed["state"] == "COMPLETED"
    assert indexed["result"]["inventory"][0]["path"] == "run.json"
    assert not (root / "runs" / indexed["run_id"]).exists()

    assert main(
        ["_verify-external", indexed["run_id"]],
        service=service,
    ) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["valid"] is True


def test_capabilities_and_run_state_disclose_controlled_provider_provenance(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider(
            [
                {
                    "summary": "Controlled fixture has no further action.",
                    "sources": [],
                    "claims": [],
                    "branch_proposals": [],
                    "gaps": [],
                    "coverage": [],
                    "stop_reason": "No novel useful next action remains.",
                }
            ]
        ),
    )

    capabilities = service.capabilities()
    assert capabilities["provider_kind"] == "injected_controlled"
    assert capabilities["test_mode"] is True
    assert capabilities["archive_shared"] is False
    assert capabilities["durable_supervisor"] is False
    assert capabilities["feature_status"] == {
        "archive_shared": "NOT_VERIFIED",
        "durable_supervisor": "NOT_VERIFIED",
    }

    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="controlled-provider-state",
        roster=minimal_qualified_roster(),
    )
    assert started["provider_kind"] == "injected_controlled"
    assert started["test_mode"] is True
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])
    assert terminal["provider_kind"] == "scripted_fixture"
    assert terminal["test_mode"] is True
    assert terminal["result"]["provider_kind"] == "scripted_fixture"
    assert terminal["result"]["test_mode"] is True


def test_mcp_exposes_exact_tools_with_read_only_annotations() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {
        "capabilities",
        "list_profiles",
        "get_profile",
        "get_profile_template",
        "create_profile",
        "adapt_profile",
        "list_panels",
        "get_panel",
        "create_panel",
        "adapt_panel",
        "list_presets",
        "get_preset",
        "list_templates",
        "get_template",
        "save_template",
        "resolve_roster",
        "start_research",
        "get_research",
        "provide_research_input",
        "resume_research",
        "continue_research",
        "cancel_research",
        "list_runs",
        "search_evidence",
        "list_artifacts",
        "read_artifact",
        "verify_run",
    }
    for name in {
        "capabilities",
        "list_profiles",
        "get_profile",
        "get_profile_template",
        "list_panels",
        "get_panel",
        "list_presets",
        "get_preset",
        "list_templates",
        "get_template",
        "resolve_roster",
        "get_research",
        "list_runs",
        "search_evidence",
        "list_artifacts",
        "read_artifact",
        "verify_run",
    }:
        assert by_name[name].annotations.read_only_hint is True
        assert by_name[name].annotations.destructive_hint is False
    for name in {
        "create_profile",
        "adapt_profile",
        "create_panel",
        "adapt_panel",
        "save_template",
        "start_research",
        "provide_research_input",
        "resume_research",
        "continue_research",
        "cancel_research",
    }:
        assert by_name[name].annotations.read_only_hint is False
        assert by_name[name].annotations.idempotent_hint is True


def _resolve_schema(root: dict[str, Any], node: Any) -> Any:
    if isinstance(node, dict) and "$ref" in node:
        current: Any = root
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            current = current[part]
        extras = {key: value for key, value in node.items() if key != "$ref"}
        if isinstance(current, dict):
            return {**current, **extras}
        return current
    return node


def _schema_enums(node: Any, root: dict[str, Any] | None = None) -> list[set[str]]:
    if root is None and isinstance(node, dict):
        root = node
    elif root is None:
        root = {}
    node = _resolve_schema(root, node)
    found: list[set[str]] = []
    if isinstance(node, dict):
        if "enum" in node:
            found.append({str(item) for item in node["enum"]})
        for key, value in node.items():
            if key == "$defs":
                continue
            found.extend(_schema_enums(value, root))
    elif isinstance(node, list):
        for item in node:
            found.extend(_schema_enums(item, root))
    return found


def _schema_property_names(node: Any, root: dict[str, Any] | None = None) -> set[str]:
    if root is None and isinstance(node, dict):
        root = node
    elif root is None:
        root = {}
    node = _resolve_schema(root, node)
    names: set[str] = set()
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            names.update(str(key) for key in properties)
        for key, value in node.items():
            if key == "$defs":
                continue
            names |= _schema_property_names(value, root)
    elif isinstance(node, list):
        for item in node:
            names |= _schema_property_names(item, root)
    return names


def _tool_error_text(result: Any) -> str:
    parts = [str(result)]
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
    structured = getattr(result, "structured_content", None)
    if structured:
        parts.append(json.dumps(structured, default=str))
    return "\n".join(parts)


def _call_tool_message(server: Any, name: str, arguments: dict[str, Any]) -> str:
    try:
        result = asyncio.run(server.call_tool(name, arguments))
    except Exception as exc:
        return str(exc)
    if getattr(result, "is_error", False):
        return _tool_error_text(result)
    raise AssertionError(f"{name} accepted invalid arguments: {result}")


def test_mcp_list_and_search_output_schemas_name_drops_and_warnings() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    for name, field in (
        ("list_profiles", "dropped"),
        ("list_panels", "dropped"),
        ("list_presets", "dropped"),
        ("list_runs", "warnings"),
        ("search_evidence", "warnings"),
    ):
        schema = by_name[name].output_schema
        assert field in _schema_property_names(schema, schema), (name, field)


def test_mcp_list_profiles_schema_closes_capability_without_states() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    schema = {tool.name: tool for tool in tools}["list_profiles"].input_schema
    properties = schema["properties"]
    assert "states" not in properties
    assert any(
        {item.value for item in Capability} <= values
        for values in _schema_enums(properties["capability"], schema)
    )


def test_mcp_list_profiles_schema_omits_states_parameter() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    schema = {tool.name: tool for tool in tools}["list_profiles"].input_schema
    assert "states" not in (schema.get("properties") or {})


def test_mcp_resolve_roster_schema_closes_client_kind_members_and_topology() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    resolve = {tool.name: tool for tool in tools}["resolve_roster"]
    schema = resolve.input_schema
    properties = schema["properties"]
    assert any(
        ROSTER_CLIENT_KINDS <= values
        for values in _schema_enums(properties["selecting_client"], schema)
    )
    assert ROSTER_MEMBER_CLIENT_FIELDS <= _schema_property_names(properties["members"], schema)
    assert "qualification_state" not in _schema_property_names(properties["members"], schema)
    assert "member_focus" in properties
    assert any(
        ROSTER_TOPOLOGIES <= values
        for values in _schema_enums(properties["topology"], schema)
    )
    description = resolve.description or ""
    assert "profile_content_sha256" in description
    assert "get_profile" in description
    assert "content_sha256" in description
    assert "OTHER" in description
    assert "ROSTER_FOCUS_REQUIRED" in description
    assert "never auto-promotes" not in description


def test_mcp_resolve_roster_unknown_client_kind_names_allowed_values() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    message = _call_tool_message(
        server,
        "resolve_roster",
        {
            "selecting_client": {
                "client_kind": "MCP",
                "client_name": "hermes",
            },
            "selection_reason": "hermes over MCP",
            "members": [
                {
                    "member_id": "only",
                    "profile_id": "p1",
                    "profile_version": "1.0.0",
                    "profile_content_sha256": "a" * 64,
                    "mission": "m",
                    "focus": "f",
                    "starter_queries": ["q"],
                }
            ],
        },
    )
    for kind in ROSTER_CLIENT_KINDS:
        assert kind in message


class _RosterCaptureService(FakeService):
    def resolve_roster(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("resolve_roster", (), kwargs))
        return {
            "roster": {"schema_version": "roster.v1"},
            "source": "explicit",
            "member_usage": [],
        }


def test_mcp_resolve_roster_passes_plain_dicts_to_the_engine() -> None:
    service = _RosterCaptureService()
    server = create_server(service=service, advanced=True)  # type: ignore[arg-type]
    member = {
        "member_id": "only",
        "profile_id": "p1",
        "profile_version": "1.0.0",
        "profile_content_sha256": "a" * 64,
        "mission": "m",
        "focus": "f",
        "starter_queries": ["q"],
    }
    result = asyncio.run(
        server.call_tool(
            "resolve_roster",
            {
                "selecting_client": {
                    "client_kind": "OTHER",
                    "client_name": "hermes",
                },
                "selection_reason": "explicit member from get_profile",
                "members": [member],
                "topology": "SINGLE",
            },
        )
    )
    assert result.is_error is False
    kwargs = service.calls[-1][2]
    assert kwargs["selecting_client"] == {
        "client_kind": "OTHER",
        "client_name": "hermes",
    }
    assert kwargs["members"] == [member]
    assert kwargs["topology"] == "SINGLE"


def test_mcp_start_returns_structured_poll_response() -> None:
    service = FakeService()
    server = create_server(service=service)  # type: ignore[arg-type]
    result = asyncio.run(
        server.call_tool(
            "start_research",
            {
                "request": {"question": "q", "deliverable": "d"},
                "idempotency_key": "same-key",
                "roster": minimal_qualified_roster(),
            },
        )
    )
    assert result.is_error is False
    assert result.structured_content == {
        "run_id": "rs_test",
        "state": "QUEUED",
        "poll_after_ms": 1000,
    }
    assert service.calls[0][2]["idempotency_key"] == "same-key"


def test_stable_artifact_resource_reads_retained_bytes() -> None:
    server = create_server(service=FakeService())  # type: ignore[arg-type]
    contents = asyncio.run(server.read_resource("research://runs/rs_test/artifacts/a1"))
    item = list(contents)[0]
    assert item.content == b"retained bytes"


def test_shared_runs_cross_clients_but_private_runs_do_not(tmp_path: Any) -> None:
    catalog = Catalog(tmp_path)
    launched: list[str] = []
    client_a = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=launched.append,
    )
    client_b = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="codex",
        catalog=catalog,
        launcher=launched.append,
    )
    base = {"question": "q", "deliverable": "d"}
    shared = client_a.start_research({**base, "visibility": "shared"}, idempotency_key="shared-1", roster=minimal_qualified_roster())
    private = client_a.start_research({**base, "visibility": "private"}, idempotency_key="private-1", roster=minimal_qualified_roster())

    shared_lease = catalog.acquire_lease(shared["run_id"], "privacy-test")
    assert client_b.get_research(shared["run_id"])["run_id"] == shared["run_id"]
    with pytest.raises(ServiceError):
        client_b.get_research(private["run_id"])
    assert [item["run_id"] for item in client_b.list_runs()["runs"]] == [shared["run_id"]]
    with pytest.raises(ServiceError):
        client_b.cancel_research(private["run_id"], idempotency_key="foreign-cancel")
    assert launched == [shared["run_id"], private["run_id"]]
    catalog.release_lease(shared["run_id"], "privacy-test", shared_lease.token)


def test_resume_idempotency_is_stable_across_clients_and_failures(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    run_id, request_id = _prepare_input_gate(tmp_path, catalog)
    binder = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
    )
    binder.provide_research_input(
        run_id,
        {"request_id": request_id, "response": {"answer": "Proceed."}},
        idempotency_key="bind-before-resume",
    )
    assert binder.get_research(run_id)["state"] == "PAUSED"
    entered = threading.Event()
    release = threading.Event()
    launches: list[str] = []

    def blocking_launch(run_id: str) -> None:
        launches.append(run_id)
        entered.set()
        assert release.wait(3)

    cursor_client = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=blocking_launch,
    )
    codex = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="codex",
        catalog=catalog,
        launcher=blocking_launch,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cursor_client.resume_research, run_id, idempotency_key="resume-1")
        assert entered.wait(3)
        second = pool.submit(codex.resume_research, run_id, idempotency_key="resume-1")
        # The durable resume election completes before the supervisor launch.
        # Replays read live state and never wait for or duplicate that launch.
        second_result = second.result(timeout=3)
        assert second_result["state"] == "RUNNING"
        release.set()
        first_result = first.result(timeout=3)

    assert launches == [run_id]
    assert second_result == first_result

    another = catalog.create_run(
        {"question": "other", "deliverable": "d", "visibility": "shared"},
        owner_id="same-owner",
        client_id="cursor",
    )
    with pytest.raises(ServiceError) as conflict:
        codex.resume_research(another.run_id, idempotency_key="resume-1")
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    assert launches == [run_id]

    failed = catalog.reserve_mutation(
        "same-owner",
        "resume_research",
        "resume-failed",
        {"run_id": run_id},
    )
    catalog.fail_mutation(failed, "original launch failed")
    with pytest.raises(ServiceError) as replay_failed:
        codex.resume_research(run_id, idempotency_key="resume-failed")
    assert replay_failed.value.code == "CATALOG_ERROR"
    assert "original launch failed" in replay_failed.value.message
    assert launches == [run_id]


def test_provide_input_idempotency_binds_once_without_implicit_resume(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    run_id, request_id = _prepare_input_gate(tmp_path, catalog)
    launches: list[str] = []

    cursor_client = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=launches.append,
    )
    codex = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="codex",
        catalog=catalog,
        launcher=launches.append,
    )
    payload = {"request_id": request_id, "response": {"answer": "Proceed."}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            cursor_client.provide_research_input,
            run_id,
            payload,
            idempotency_key="input-1",
        )
        second = pool.submit(
            codex.provide_research_input,
            run_id,
            payload,
            idempotency_key="input-1",
        )
        second_result = second.result(timeout=3)
        first_result = first.result(timeout=3)

    assert first_result == second_result
    assert first_result["run"]["state"] == "PAUSED"
    assert launches == []
    with catalog._connection() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM input_bindings WHERE run_id=?", (run_id,)
        ).fetchone()[0] == 1

    with pytest.raises(ServiceError) as conflict:
        codex.provide_research_input(
            run_id,
            {"request_id": request_id, "response": {"answer": "Do not proceed."}},
            idempotency_key="input-1",
        )
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"

    failed = catalog.reserve_mutation(
        "same-owner",
        "provide_research_input",
        "input-failed",
        {"run_id": run_id, "input": payload},
    )
    catalog.fail_mutation(failed, "original input write failed")
    with pytest.raises(ServiceError) as replay_failed:
        codex.provide_research_input(
            run_id,
            payload,
            idempotency_key="input-failed",
        )
    assert replay_failed.value.code == "CATALOG_ERROR"
    assert "original input write failed" in replay_failed.value.message
    assert launches == []


def test_input_is_consumed_once_and_changes_resumed_provider_invocation(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    provider = ScriptedProvider(
        [
            _input_gate_output(),
            {
                "summary": "The bounded owner response was applied.",
                "sources": [],
                "claims": [],
                "branch_proposals": [],
                "gaps": [],
                "coverage": [],
                "stop_reason": "No novel useful next action remains.",
            },
        ]
    )
    launches: list[str] = []
    service: ResearchService

    def launch(run_id: str) -> None:
        launches.append(run_id)
        service.supervise(run_id)

    service = ResearchService(
        root=tmp_path,
        owner_id="same-owner",
        client_id="cursor",
        catalog=catalog,
        launcher=launch,
        provider_factory=lambda: provider,
    )
    record = catalog.start_run(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        owner_id="same-owner",
        client_id="cursor",
        idempotency_key="input-e2e-start",
    )
    run_id = record.run_id
    launch(run_id)
    waiting = service.get_research(run_id)
    assert waiting["state"] == "WAITING_FOR_INPUT"
    pending = waiting["input_required"][0]
    assert pending["state"] == "OPEN"

    supplied = service.provide_research_input(
        run_id,
        {
            "request_id": pending["request_id"],
            "response": {"answer": "Pursue the source."},
        },
        idempotency_key="input-e2e-bind",
    )
    assert supplied["run"]["state"] == "PAUSED"
    assert supplied["input"]["state"] == "BOUND"
    assert len(provider.invocations) == 1
    paused = service.get_research(run_id)
    assert paused["progress"]["input_required"] == []
    assert paused["progress"]["bound_inputs_awaiting_resume"] == 1

    # The operational database can be rebuilt while the run is paused: the
    # controller checkpoint owns the request and the immutable input artifact
    # advances it to BOUND without inventing a provider result.
    for suffix in ("", "-wal", "-shm"):
        database = Path(str(tmp_path / "catalog.sqlite") + suffix)
        if database.exists():
            database.unlink()
    catalog = Catalog.rebuild_from_archives(tmp_path)
    service.catalog = catalog
    rebuilt = catalog.get_run(run_id, "same-owner", "cursor")
    assert str(rebuilt.state) == "PAUSED"
    assert catalog.list_input_bindings(run_id, "same-owner", "cursor")[0][
        "state"
    ] == "BOUND"

    terminal = service.resume_research(run_id, idempotency_key="input-e2e-resume")
    assert terminal["state"] == "COMPLETED"
    replay = service.resume_research(run_id, idempotency_key="input-e2e-resume")
    assert replay["state"] == "COMPLETED"
    assert len(provider.invocations) == 2
    assert launches == [run_id, run_id]

    resumed = provider.invocations[1]
    assert resumed.resume is True
    assert resumed.session_id == provider.invocations[0].session_id
    assert len(resumed.research_inputs) == 1
    consumed = resumed.research_inputs[0]
    assert consumed["request_id"] == pending["request_id"]
    assert consumed["state"] == "CONSUMED"
    assert consumed["consumed_by_attempt_id"] == resumed.attempt_id
    prompt = _build_prompt(resumed)
    assert '"answer": "Pursue the source."' in prompt
    assert "owner_input_bindings" in prompt

    checkpoint = catalog.load_checkpoint(run_id, "same-owner", "cursor")
    assert checkpoint is not None
    assert checkpoint["pending_input_requests"][0]["state"] == "CONSUMED"
    assert checkpoint["input_bindings"][0]["state"] == "CONSUMED"
    assert checkpoint["followups"][0]["state"] == "resolved"
    assert catalog.verify_run(run_id, "same-owner", "cursor").valid


def test_get_research_does_not_relaunch_a_newborn_queued_run(tmp_path: Path) -> None:
    """A just-started QUEUED run has no lease yet; that is not an orphan.

    get_research used to treat missing lease_owner as recovery and CIM-launch a
    new supervisor on every poll. On Windows that storms Win32_Process.Create
    and flakes test_mcp_stdio_survives_disconnect_and_reconnects_cross_client.
    """

    launches: list[str] = []
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=launches.append,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d", "visibility": "shared", "search_plan": {"default": "web_first"}},
        idempotency_key="newborn-1",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    assert started["state"] == "QUEUED"
    assert launches == [run_id]
    for _ in range(20):
        polled = service.get_research(run_id)
        assert polled["state"] == "QUEUED"
        assert "recovery_requested" not in polled
    assert launches == [run_id]


def test_polling_recovers_expired_supervisor_but_respects_active_lease(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared", "search_plan": {"default": "web_first"}},
        owner_id="owner",
        client_id="cursor",
    )
    lease = catalog.acquire_lease(run.run_id, "orphaned-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        client_id="cursor",
        fencing_token=lease.fencing_token,
    )
    catalog.save_checkpoint(
        run.run_id,
        {"route_mode": "SINGLE", "branches": [], "attempts": []},
        owner_id="owner",
        client_id="cursor",
        fencing_token=lease.fencing_token,
    )
    launches: list[str] = []
    codex = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=launches.append,
    )
    active = codex.get_research(run.run_id)
    assert "recovery_requested" not in active
    assert launches == []

    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run.run_id,),
        )
    recovered = codex.get_research(run.run_id)
    assert recovered["recovery_requested"] is True
    assert recovered["progress"]["route_mode"] == "SINGLE"
    assert launches == [run.run_id]


def test_concurrent_orphan_polls_execute_provider_only_once(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared", "search_plan": {"default": "web_first"}},
        owner_id="owner",
        client_id="cursor",
    )
    lease = catalog.acquire_lease(run.run_id, "dead-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        client_id="cursor",
        fencing_token=lease.fencing_token,
    )
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run.run_id,),
        )
    provider = ScriptedProvider(
        [
            {
                "summary": "Recovered once.",
                "sources": [],
                "claims": [],
                "branch_proposals": [],
                "gaps": [],
                "coverage": [],
                "stop_reason": "No novel useful next action remains.",
            }
        ],
        resolved_model="grok-4.6",
    )
    threads: list[threading.Thread] = []
    threads_lock = threading.Lock()
    service: ResearchService

    def launch(run_id: str) -> None:
        thread = threading.Thread(target=service.supervise, args=(run_id,))
        with threads_lock:
            threads.append(thread)
        thread.start()

    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=launch,
        provider_factory=lambda: provider,
    )
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _: service.get_research(run.run_id), range(5)))
    # Settle on "no new supervisors AND none still running". Breaking on the
    # first condition alone let a thread that outlived its five-second join
    # keep working while the assertions below already ran, which is why this
    # test went red under CI load on 2026-08-19.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with threads_lock:
            snapshot = list(threads)
        for thread in snapshot:
            thread.join(timeout=5)
        with threads_lock:
            if len(snapshot) == len(threads) and not any(
                thread.is_alive() for thread in threads
            ):
                break
    with threads_lock:
        assert not any(thread.is_alive() for thread in threads)
    assert len(provider.invocations) == 1
    assert service.get_research(run.run_id)["state"] == "COMPLETED"


def test_nonrepresentable_terminal_run_is_reported_receipted_and_sealed(tmp_path: Any) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    result = {
        "run_id": run.run_id,
        "request": run.request,
        "state": "COMPLETED",
        "route_mode": "SINGLE",
        "route_reason": "No material expansion was useful.",
        "branches": [],
        "attempts": [],
        "sources": [],
        "claims": [],
        "evidence": [],
        "followups": [],
        "coverage": [],
        "retained_artifacts": [],
        "source_aliases": {},
        "staged_results": {},
        "provider_receipts": [],
        "summaries": [],
        "warnings": [],
        "stop_reason": "No useful next action.",
        "error": None,
        "created_at": run.created_at,
        "completed_at": run.updated_at,
    }
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    service._finalize(run.run_id, "COMPLETED", result, lease.fencing_token)

    terminal = catalog.get_run(run.run_id, "owner", "codex")
    assert str(terminal.state) == "COMPLETED"
    assert catalog.verify_run(run.run_id, "owner", "codex").valid
    artifacts = {item["artifact_id"] for item in catalog.list_artifacts(run.run_id, "owner", "codex")}
    assert artifacts == {
        "controller-result-v1",
        "research-record-v1",
        "report-md",
        "run-receipt-v1",
    }
    receipt = json.loads(
        service.read_artifact(run.run_id, "run-receipt-v1")["data_base64"].encode("ascii")
        and base64.b64decode(service.read_artifact(run.run_id, "run-receipt-v1")["data_base64"])
    )
    assert receipt["contract_emitted"] is False
    assert receipt["state"] == "COMPLETED"
    assert receipt["profile_selections"] == []


def test_finalize_surfaces_failed_branches_in_issue_packet_report_and_get_research(
    tmp_path: Any,
) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    result = {
        "run_id": run.run_id,
        "request": run.request,
        "state": "COMPLETED",
        "selection_mode": "CLIENT_SELECTED",
        "route_mode": "PANEL",
        "route_reason": "Client-selected panel.",
        "branches": [],
        "attempts": [],
        "sources": [],
        "claims": [],
        "evidence": [],
        "followups": [],
        "coverage": [],
        "retained_artifacts": [],
        "source_aliases": {},
        "staged_results": {},
        "provider_receipts": [],
        "summaries": [],
        "warnings": [],
        "failed_branches": [
            {
                "branch_id": "licenses-provenance:2",
                "attempt_id": "att_iso_1",
                "code": "BLOCKED_PROVIDER_ISOLATION",
                "message": "a non-sterile skill remains active",
            },
            {
                "branch_id": "minimal-change:2",
                "attempt_id": "att_iso_2",
                "code": "BLOCKED_PROVIDER_ISOLATION",
                "message": "a non-sterile skill remains active",
            },
        ],
        "stop_reason": (
            "Novel actionable gaps remain and are preserved as FOLLOWUP_REQUIRED."
        ),
        "error": None,
        "created_at": run.created_at,
        "completed_at": run.updated_at,
    }
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    service._finalize(run.run_id, "COMPLETED", result, lease.fencing_token)

    notice = (
        "2 branch(es) failed (`BLOCKED_PROVIDER_ISOLATION`). "
        "Report it in akivavh/argus-research-swarm using the issue templates and "
        "attach `final/issue-packet.md` with authorized, redacted details. "
        "See `docs/TROUBLESHOOTING.md`."
    )
    response = service.get_research(run.run_id)
    assert response["state"] == "COMPLETED"
    assert response["failed_branch_count"] == 2
    assert response["failed_branch_codes"] == ["BLOCKED_PROVIDER_ISOLATION"]
    assert response["failed_branch_notice"] == notice

    artifacts = {
        item["artifact_id"]
        for item in catalog.list_artifacts(run.run_id, "owner", "codex")
    }
    assert "issue-packet-md" in artifacts
    assert "report-md" in artifacts
    receipt = json.loads(
        base64.b64decode(
            service.read_artifact(run.run_id, "run-receipt-v1")["data_base64"]
        )
    )
    assert "issue-packet-md" in receipt["terminal_artifact_ids"]

    report = base64.b64decode(
        service.read_artifact(run.run_id, "report-md")["data_base64"]
    ).decode("utf-8")
    assert report.startswith("# Research result\n\n" + notice)
    packet = base64.b64decode(
        service.read_artifact(run.run_id, "issue-packet-md")["data_base64"]
    ).decode("utf-8")
    assert "BLOCKED_PROVIDER_ISOLATION" in packet
    assert "licenses-provenance:2" in packet
    assert "docs/TROUBLESHOOTING.md#blocked_provider_isolation" in packet
    assert "python scripts/reprocess_reference_run.py --run" in packet


def test_supervisor_persists_terminal_branch_and_attempt_graph(tmp_path: Any) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider(
            [
                {
                    "summary": "No useful material found.",
                    "sources": [],
                    "claims": [],
                    "branch_proposals": [],
                    "gaps": [],
                    "coverage": [],
                    "stop_reason": "No novel useful next action remains.",
                }
            ],
            resolved_model="grok-4.6",
        ),
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        idempotency_key="graph-start",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])

    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "BLOCKED", json.dumps(terminal.get("result"), indent=2)
    record = catalog.get_run(started["run_id"], "owner", "cursor")
    assert record.lease_owner is None
    assert record.lease_expires_at is None
    branches = catalog.list_branches(started["run_id"], "owner", "cursor")
    attempts = catalog.list_attempts(started["run_id"], "owner", "cursor")
    assert len(branches) == 2
    assert len(attempts) == 1
    root = next(branch for branch in branches if str(branch.branch_id) == "branch:roster-root")
    member = next(branch for branch in branches if str(branch.branch_id) != "branch:roster-root")
    assert str(root.status) == "STOPPED"
    assert str(member.status) == "STOPPED"
    assert str(attempts[0].status) == "COMPLETED"
    events = [
        json.loads(line)
        for line in catalog.archive(started["run_id"]).events_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    event_ids = {event["event_id"] for event in events}
    assert member.origin_event_id in event_ids
    assert root.origin_event_id in event_ids


def test_supervisor_archives_and_rebuilds_qualified_panel_profile(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    registry = ProfileRegistry(root / "profile-registry")
    snapshot = candidate_profile(required_inputs=[])
    registry.register(snapshot)

    def empty_output(summary: str) -> dict[str, Any]:
        return {
            "summary": summary,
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

    provider = ScriptedProvider(
        [empty_output("Method assessment complete.")],
        resolved_model="grok-4.6",
    )
    catalog = Catalog(root)

    def capacity_runner(level: int, pack: dict[str, Any]) -> dict[str, Any]:
        result = _cli_capacity_result(level, pack)
        if level == 4:
            result["errors"] = ["fixture stops after proving concurrency two"]
        return result

    capacity_pack = {
        "schema_version": "capacity-benchmark-pack.v1",
        "pack_id": "qualified-panel-service",
        "version": "1",
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "workloads": [
            {
                "workload_id": f"panel-capacity-{index}",
                "question": "Can two independent evidence lanes retain trace integrity?",
                "deliverable": "A trace-integrity fixture result.",
                "capability": "SOURCE_TRACE",
                "objective": f"Exercise sealed fixture partition {index}.",
            }
            for index in range(8)
        ],
        "config": {
            "tool_contract": {
                "version": "web-tools.v1",
                "allowed_tools": ["WebSearch", "WebFetch"],
            },
            "reasoning_effort": "provider_default",
            "subagents": False,
        },
        "pack_sha256": "",
    }
    capacity_pack["pack_sha256"] = capacity_benchmark_pack_sha256(capacity_pack)
    assert catalog.benchmark_capacity(capacity_pack, capacity_runner)[
        "chosen_max_concurrency"
    ] == 2
    order: list[tuple[str, str]] = []
    original_archive = catalog.archive_profile_selection
    original_sync = catalog.sync_execution_graph

    def archive_profile_selection(*args: Any, **kwargs: Any) -> Any:
        selected = original_archive(*args, **kwargs)
        order.append(("profile_archived", str(args[2])))
        return selected

    def sync_execution_graph(*args: Any, **kwargs: Any) -> Any:
        attempts = args[2]
        for attempt in attempts:
            value = attempt if isinstance(attempt, dict) else attempt.to_dict()
            if value.get("role") == "professional":
                order.append(("professional_graph_sync", str(value["attempt_id"])))
        return original_sync(*args, **kwargs)

    catalog.archive_profile_selection = archive_profile_selection  # type: ignore[method-assign]
    catalog.sync_execution_graph = sync_execution_graph  # type: ignore[method-assign]
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    roster = build_roster(
        roster_id="qualified-client-selected",
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            {
                "member_id": "methods",
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "mission": snapshot["mission"],
                "focus": "Assess the scientific literature and study method.",
                "starter_queries": ["offline qualified method query"],
                "lens_origin": derive_lens_origin(snapshot.get("provenance")),
                "sharpened": True,
            }
        ],
        selection_reason=(
            "CLIENT_SELECTED binding of a QUALIFIED method; Grok does not invent topology."
        ),
    )
    started = service.start_research(
        {
            "question": "Does this scientific literature establish causality?",
            "search_plan": {"default": "web_first"},
            "deliverable": "A method and quantitative assessment.",
            "mode": "AUTO",
        },
        idempotency_key="qualified-panel-service",
        roster=roster,
    )
    service.supervise(started["run_id"])

    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "COMPLETED", terminal.get("result")
    attempts = catalog.list_attempts(started["run_id"], "owner", "cursor")
    professional = next(attempt for attempt in attempts if str(attempt.role) == "professional")
    assert professional.profile_ref is not None
    assert professional.profile_ref["content_sha256"] == snapshot["content_sha256"]
    assert order.index(("profile_archived", professional.attempt_id)) < order.index(
        ("professional_graph_sync", professional.attempt_id)
    )

    invocation = next(
        item for item in provider.invocations if item.attempt_id == professional.attempt_id
    )
    prompt_payload = json.loads(_build_prompt(invocation).split("\n\n", 1)[1])
    expected_method = _web_v2_method_overlay(invocation.specialist_method)
    plan_instruction = "Your first action must be a WebSearch tool call, before text, plans, or JSON."
    expected_method["limits"] = [line for line in expected_method["limits"]
        if not line.startswith("Tools: WebSearch, WebFetch, and XSearch.")] + [plan_instruction]
    expected_method["method_checklist"] = [plan_instruction, *expected_method["method_checklist"]]
    assert prompt_payload["specialist_method"] == {
        "profile_content_sha256": snapshot["content_sha256"],
        "method": expected_method,
    }
    assert provider.receipts[invocation.session_id].prompt_sha256 == hashlib.sha256(
        _build_prompt(invocation).encode("utf-8")
    ).hexdigest()

    receipt = json.loads(
        base64.b64decode(
            service.read_artifact(started["run_id"], "run-receipt-v1")["data_base64"]
        )
    )
    assert len(receipt["profile_selections"]) == 1
    assert receipt["profile_selections"][0]["profile_ref"] == professional.profile_ref
    assert catalog.verify_run(started["run_id"], "owner", "cursor").valid

    expected_selection = receipt["profile_selections"]
    for suffix in ("", "-wal", "-shm"):
        database = Path(str(root / "catalog.sqlite") + suffix)
        if database.exists():
            database.unlink()
    rebuilt = Catalog.rebuild_from_archives(root)
    assert rebuilt.verify_run(started["run_id"], "owner", "cursor").valid
    assert rebuilt.list_profile_selections(
        started["run_id"], "owner", "cursor"
    ) == expected_selection
    rebuilt_professional = next(
        attempt
        for attempt in rebuilt.list_attempts(started["run_id"], "owner", "cursor")
        if str(attempt.role) == "professional"
    )
    assert rebuilt_professional.profile_ref == professional.profile_ref


def test_get_research_returns_compact_checkpoint_progress(tmp_path: Any) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run({"question": "q", "deliverable": "d"}, "owner", "codex")
    catalog.save_checkpoint(
        run.run_id,
        {
            "route_mode": "BATCH",
            "route_reason": "two independent homogeneous leads",
            "branches": [
                {
                    "branch_id": "b1",
                    "parent_branch_id": None,
                    "capability": "SOURCE_TRACE",
                    "status": "RUNNING",
                    "stop_reason": None,
                    "next_possible_step": None,
                }
            ],
            "attempts": [{"attempt_id": "a1", "status": "RUNNING"}],
            "coverage": [{"surface": "docs"}],
            "followups": [{"gap": "paywall", "exact_action": "obtain authorized copy"}],
            "evidence": [],
            "sources": [{"source_id": "s1"}],
            "provider_raw_output": "must not escape",
        },
        "owner",
        client_id="codex",
    )

    progress = service.get_research(run.run_id)["progress"]
    assert progress["route_mode"] == "BATCH"
    assert progress["attempt_counts"]["RUNNING"] == 1
    assert progress["source_count"] == 1
    assert progress["last_event"]["event_type"] == "RUN_CREATED"
    assert "provider_raw_output" not in json.dumps(progress)


def test_artifact_reads_are_bounded_and_range_exact(tmp_path: Any) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run({"question": "q", "deliverable": "d"}, "owner", "codex")
    raw = bytes(range(256)) * 5000
    catalog.add_artifact(run.run_id, "large", raw, "application/pdf", "owner", client_id="codex")

    first = service.read_artifact(run.run_id, "large", offset=0, length=700_000)
    second = service.read_artifact(
        run.run_id,
        "large",
        offset=first["next_offset"],
        length=700_000,
    )
    recovered = base64.b64decode(first["data_base64"]) + base64.b64decode(second["data_base64"])
    assert recovered == raw
    assert first["total_size"] == len(raw)
    assert first["eof"] is False
    assert second["eof"] is True
    assert second["next_offset"] is None
    with pytest.raises(ServiceError):
        service.read_artifact(run.run_id, "large", length=1_048_577)


def test_mcp_stdio_survives_disconnect_and_reconnects_cross_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    executable, entry_prefix = _wire_test_entrypoint()
    fixture_path = tmp_path / "provider-fixture.json"
    fixture_path.write_text(
        json.dumps(
            [
                {
                    "summary": "No useful next action remains.",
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
            ]
        ),
        encoding="utf-8",
    )
    archive_root = tmp_path / "archive"
    ensure_minimal_roster_profile(archive_root)
    release_file = tmp_path / "provider-release.barrier"
    wire_request = {
        "question": "wire question",
        "search_plan": {"default": "web_first"},
        "deliverable": "wire result",
        "visibility": "shared",
    }

    # Test-only synchronization must never become a production execution knob.
    # An explicit barrier outside trusted test mode is rejected before any run
    # or provider process can be started.
    with monkeypatch.context() as invalid_environment:
        invalid_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE", str(fixture_path)
        )
        invalid_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE", str(release_file)
        )
        invalid_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS", "60"
        )
        invalid_environment.delenv("RESEARCH_SWARM_TEST_MODE", raising=False)
        with pytest.raises(ServiceError) as blocked_barrier:
            ResearchService.from_environment(root=tmp_path / "invalid-barrier")
        assert blocked_barrier.value.code == "TEST_PROVIDER_BARRIER_DISABLED"

    # A missing release never degrades into an unbounded hang or an implicit
    # success: the controlled run is sealed BLOCKED with the exact timeout.
    with monkeypatch.context() as timeout_environment:
        timeout_environment.setenv("RESEARCH_SWARM_TEST_MODE", "1")
        timeout_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE", str(fixture_path)
        )
        timeout_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE",
            str(tmp_path / "never-released.barrier"),
        )
        timeout_environment.setenv(
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS", "0.1"
        )
        timed_service = ResearchService.from_environment(
            root=tmp_path / "timed-barrier",
            client_id="timeout-client",
            launcher=lambda _: None,
        )
        timed_start = timed_service.start_research(
            wire_request,
            idempotency_key="wire-timeout-1",
            roster=minimal_qualified_roster(),
        )
        timed_service.supervise(timed_start["run_id"])
        timed_terminal = timed_service.get_research(timed_start["run_id"])
        assert timed_terminal["state"] == "BLOCKED", timed_terminal
        assert timed_terminal["result"]["failed_branches"][0]["code"] == (
            "TEST_PROVIDER_BARRIER_TIMEOUT"
        )
        assert timed_service.verify_run(timed_start["run_id"])["valid"] is True

    inherited_environment = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "RESEARCH_SWARM_TEST_MODE",
            "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE",
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE",
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS",
        }
    }
    repo_root = str(Path(__file__).resolve().parents[1])
    pythonpath = os.pathsep.join(
        part for part in (repo_root, inherited_environment.get("PYTHONPATH", "")) if part
    )
    base_env = {
        **inherited_environment,
        "PYTHONPATH": pythonpath,
        "RESEARCH_SWARM_ROOT": str(archive_root),
        "RESEARCH_SWARM_OWNER_ID": "wire-owner",
        "RESEARCH_SWARM_TEST_MODE": "1",
        "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE": str(fixture_path),
        "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE": str(release_file),
        "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS": "60",
    }

    async def first_client() -> str:
        params = StdioServerParameters(
            command=executable,
            args=[*entry_prefix, "mcp", "--advanced"],
            env={**base_env, "RESEARCH_SWARM_CLIENT_ID": "cursor"},
        )
        with _mcp_server_stderr() as errors:
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    assert {tool.name for tool in listed.tools} == {
                        "capabilities",
                        "list_profiles",
                        "get_profile",
                        "get_profile_template",
                        "create_profile",
                        "adapt_profile",
                        "list_panels",
                        "get_panel",
                        "create_panel",
                        "adapt_panel",
                        "list_presets",
                        "get_preset",
                        "list_templates",
                        "get_template",
                        "save_template",
                        "resolve_roster",
                        "start_research",
                        "get_research",
                        "provide_research_input",
                        "resume_research",
                        "continue_research",
                        "cancel_research",
                        "list_runs",
                        "search_evidence",
                        "list_artifacts",
                        "read_artifact",
                        "verify_run",
                    }
                    capabilities = await session.call_tool("capabilities")
                    assert capabilities.structured_content["requested_model"] == "grok-4.6"
                    started = await session.call_tool(
                        "start_research",
                        {
                            "request": wire_request,
                            "idempotency_key": "wire-start-1",
                            "roster": minimal_qualified_roster(),
                        },
                    )
                    assert started.is_error is False
                    run_id = started.structured_content["run_id"]
                    deadline = time.monotonic() + 30
                    while True:
                        running = await session.call_tool(
                            "get_research", {"run_id": run_id}
                        )
                        assert running.is_error is False
                        state = running.structured_content["state"]
                        if state in {"FAILED", "BLOCKED", "CANCELLED", "COMPLETED"}:
                            raise AssertionError(
                                "expected RUNNING under provider barrier, got "
                                f"{state}: {running.structured_content.get('result')}"
                            )
                        progress = running.structured_content.get("progress", {})
                        attempt_counts = progress.get("attempt_counts", {})
                        if state == "RUNNING" and attempt_counts.get("RUNNING") == 1:
                            break
                        assert time.monotonic() < deadline
                        await asyncio.sleep(0.05)
                    assert release_file.exists() is False
                    leased = Catalog(archive_root).get_run(
                        run_id,
                        owner_id="wire-owner",
                        client_id="cursor",
                    )
                    assert leased.state.value == "RUNNING"
                    assert leased.lease_owner is not None
                    assert leased.lease_expires_at is not None
                    return run_id

    async def second_client(run_id: str) -> None:
        params = StdioServerParameters(
            command=executable,
            args=[*entry_prefix, "mcp", "--advanced"],
            env={**base_env, "RESEARCH_SWARM_CLIENT_ID": "codex"},
        )
        with _mcp_server_stderr() as errors:
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    replay = await session.call_tool(
                        "start_research",
                        {
                            "request": wire_request,
                            "idempotency_key": "wire-start-1",
                            "roster": minimal_qualified_roster(),
                        },
                    )
                    assert replay.is_error is False
                    assert replay.structured_content["run_id"] == run_id
                    listed_runs = await session.call_tool("list_runs")
                    assert [item["run_id"] for item in listed_runs.structured_content["runs"]] == [
                        run_id
                    ]
                    deadline = time.monotonic() + 20
                    while True:
                        polled = await session.call_tool("get_research", {"run_id": run_id})
                        assert polled.is_error is False
                        if polled.structured_content["state"] in {
                            "COMPLETED",
                            "BLOCKED",
                            "FAILED",
                            "CANCELLED",
                        }:
                            break
                        assert time.monotonic() < deadline
                        await asyncio.sleep(0.1)
                    assert polled.structured_content["state"] == "COMPLETED"
                    artifacts = await session.call_tool("list_artifacts", {"run_id": run_id})
                    ids = {item["artifact_id"] for item in artifacts.structured_content["artifacts"]}
                    assert {
                        "controller-result-v1",
                        "research-record-v1",
                        "report-md",
                        "run-receipt-v1",
                    } <= ids

    async def third_client(run_id: str) -> None:
        params = StdioServerParameters(
            command=executable,
            args=[*entry_prefix, "mcp", "--advanced"],
            env={**base_env, "RESEARCH_SWARM_CLIENT_ID": "claude-desktop"},
        )
        with _mcp_server_stderr() as errors:
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    final = await session.call_tool("get_research", {"run_id": run_id})
                    assert final.is_error is False
                    assert final.structured_content["state"] == "COMPLETED"
                    report = await session.call_tool(
                        "read_artifact",
                        {"run_id": run_id, "artifact_id": "report-md"},
                    )
                    assert b"No frozen SharedResearchContract" in base64.b64decode(
                        report.structured_content["data_base64"]
                    )
                    verified = await session.call_tool("verify_run", {"run_id": run_id})
                    diagnostic_dir = None
                    diagnostic_root = os.environ.get(
                        "RESEARCH_SWARM_TEST_RECONNECT_DIAGNOSTICS"
                    )
                    if diagnostic_root:
                        import sqlite3

                        diagnostic_dir = Path(diagnostic_root) / run_id
                        diagnostic_dir.mkdir(parents=True, exist_ok=False)
                        diagnostic = {
                            "verify_run": verified.structured_content,
                            "get_research": final.structured_content,
                            "snapshot_after_verify_non_atomic": True,
                        }
                        try:
                            database = (archive_root / "catalog.sqlite").resolve()
                            with contextlib.closing(
                                sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
                            ) as connection:
                                connection.row_factory = sqlite3.Row
                                row = connection.execute(
                                    "SELECT * FROM runs WHERE run_id = ?", (run_id,)
                                ).fetchone()
                                diagnostic["catalog_row"] = dict(row) if row else None
                            source = archive_root / "runs" / run_id
                            snapshot = diagnostic_dir / "run-before-tamper"
                            if snapshot.resolve().is_relative_to(source.resolve()):
                                raise ValueError("diagnostic snapshot must be outside run")
                            shutil.copytree(source, snapshot)
                            diagnostic["snapshot_files"] = [
                                {
                                    "path": path.relative_to(snapshot).as_posix(),
                                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                    "bytes": path.stat().st_size,
                                }
                                for path in sorted(snapshot.rglob("*"))
                                if path.is_file()
                            ]
                        except (OSError, sqlite3.Error, ValueError) as capture_error:
                            diagnostic["capture_error"] = repr(capture_error)
                        (diagnostic_dir / "before-assert.json").write_text(
                            json.dumps(diagnostic, indent=2, default=str) + "\n",
                            encoding="utf-8",
                        )
                    assert verified.structured_content["valid"] is True, (
                        verified.structured_content
                    )
                    report_path = archive_root / "runs" / run_id / "final" / "report.md"
                    retained = report_path.read_bytes()
                    report_path.write_bytes(retained + b"\npost-seal tamper\n")
                    tampered = await session.call_tool("verify_run", {"run_id": run_id})
                    if diagnostic_dir is not None:
                        (diagnostic_dir / "after-tamper.json").write_text(
                            json.dumps(tampered.structured_content, indent=2) + "\n",
                            encoding="utf-8",
                        )
                    assert tampered.is_error is False
                    assert tampered.structured_content["valid"] is False
                    assert any(
                        "hash mismatch" in error
                        for error in tampered.structured_content["errors"]
                    )

    run_id = asyncio.run(first_client())
    # Exiting the first stdio context terminates that client-owned MCP process.
    still_leased = Catalog(archive_root).get_run(
        run_id,
        owner_id="wire-owner",
        client_id="codex",
    )
    assert still_leased.state.value == "RUNNING"
    assert still_leased.lease_owner is not None
    release_file.write_bytes(b"release\n")
    asyncio.run(second_client(run_id))
    asyncio.run(third_client(run_id))


def test_finished_run_indexes_evidence_and_source_snapshots(tmp_path: Path) -> None:
    url = "https://docs.example.test/policy"
    quote = "The primary policy requires retained evidence."
    output = {
        "summary": "Primary documentation retained.",
        "sources": [
            {
                "source_id": "official",
                "parent_source_id": None,
                "kind": "material",
                "url": url,
                "title": "Policy",
                "publisher": "Example",
                "authority": "primary_publisher",
                "scope": "about_the_world",
                "observed_at": "2026-08-13",
                "access_state": "retrieved",
                "exact_gap": None,
            }
        ],
        "claims": [
            {
                "claim_id": "policy-claim",
                "parent_claim_id": None,
                "text": quote,
                "claim_type": "material",
                "source_id": "official",
                "relation": "supports",
                "quote": quote,
                "locator": None,
                "temporal_state": "current_snapshot",
                "exact_gap": None,
                "actionable_gap": False,
                "source_says": True,
                "evidence_supports": True,
                "semantic_rationale": "The retained text exactly states the claim.",
                "limitation_scope": None,
            }
        ],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "No novel useful next action remains.",
    }
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider(
            [
                {
                    "output": output,
                    "artifacts": [
                        ProviderArtifact(
                            source_id="official",
                            url=url,
                            media_type="text/plain",
                            raw_bytes=(quote + "\n").encode(),
                            payload_kind="host_http_response",
                            raw_http_response_verified=True,
                        )
                    ],
                }
            ],
            resolved_model="grok-4.6",
        ),
    )
    started = service.start_research(
        {"question": "What is required?", "deliverable": "Evidence answer", "search_plan": {"default": "web_first"}},
        idempotency_key="indexed-run",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])

    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "COMPLETED", json.dumps(terminal.get("result"), indent=2)
    matches = service.search_evidence("retained", run_id=started["run_id"])["matches"]
    assert matches[0]["evidence_id"].startswith("evidence:")
    assert matches[0]["text"] == quote
    artifacts = service.list_artifacts(started["run_id"])["artifacts"]
    ids = {item["artifact_id"] for item in artifacts}
    assert any(value.startswith("source-raw-") for value in ids)
    canonical_id = next(value for value in ids if value.startswith("source-canonical-"))
    retained = base64.b64decode(
        service.read_artifact(started["run_id"], canonical_id)["data_base64"]
    )
    assert quote.encode() in retained
    assert "shared-research-contract-v1" in ids


def test_terminal_run_indexes_every_provider_attempt_artifact(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "provider-index-test")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        client_id="codex",
        fencing_token=lease.fencing_token,
    )
    provider_dir = catalog.archive(run.run_id).path / "provider" / "attempt-safe"
    provider_dir.mkdir(parents=True)
    attempt_id = "attempt:branch:principal:1"
    session_id = str(uuid.uuid4())
    campaign_id = "campaign-fixture"
    campaign_stage_id = "C0"
    authorization_sha256 = "a" * 64
    authorization_grant_sha256 = "b" * 64
    content = {
        "prompt": b"sealed prompt\n",
        "schema": b'{"type":"object"}',
        "command": b'["grok","--model","grok-4.6"]',
        "authorization": json.dumps(
            {
                "campaign_id": campaign_id,
                "authorization_sha256": authorization_sha256,
                "stage_id": campaign_stage_id,
                "run_id": run.run_id,
                "attempt_id": attempt_id,
                "session_id": session_id,
                "requested_model": "grok-4.6",
                "tool_contract": "WEB",
                "allowed_tools": ["WebSearch", "WebFetch"],
                "frozen_corpus_sha256": None,
                "frozen_corpus_payload_sha256": None,
                "authorization_grant_path": "live-campaigns/fixture/grant.json",
                "authorization_grant_sha256": authorization_grant_sha256,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
        "session_binding": json.dumps(
            {
                "run_id": run.run_id,
                "attempt_id": attempt_id,
                "session_id": session_id,
                "resume": False,
                "tool_contract": "WEB",
                "frozen_corpus_sha256": None,
                "frozen_corpus_payload_sha256": None,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
        "stdout": b'{"summary":"ok"}',
        "stderr": b"",
        "terminal": b'{"exit_code":0,"state":"completed"}',
        "trace": b"trace-fixture",
    }
    preflight_base = {
        "requested_model": "grok-4.6",
        "expected_backend_model": "grok-4.6-build",
        "available_aliases": ["grok-4.6"],
        "catalog_output_sha256": "0" * 64,
    }
    preflight_hash = hashlib.sha256(
        json.dumps(
            preflight_base,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    preflight = {**preflight_base, "sha256": preflight_hash}
    content["preflight"] = json.dumps(
        preflight,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    filenames = {
        "prompt": "prompt.md",
        "schema": "schema.json",
        "command": "command.json",
        "preflight": "preflight.json",
        "authorization": "authorization.json",
        "session_binding": "session-binding.json",
        "stdout": "stdout.json",
        "stderr": "stderr.txt",
        "terminal": "terminal.json",
        "trace": "trace.tar.gz",
        "receipt": "receipt.json",
    }
    paths = {kind: str(provider_dir / name) for kind, name in filenames.items()}
    for kind, raw in content.items():
        (provider_dir / filenames[kind]).write_bytes(raw)
    receipt = {
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "expected_backend_model": "grok-4.6-build",
        "resolved_model": "grok-4.6",
        "observed_backend_model": "grok-4.6-build",
        "session_id": session_id,
        "attempt_id": attempt_id,
        "tool_contract": "WEB",
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
        "campaign_id": campaign_id,
        "authorization_sha256": authorization_sha256,
        "campaign_stage_id": campaign_stage_id,
        "authorization_grant_sha256": authorization_grant_sha256,
        "prompt_sha256": hashlib.sha256(content["prompt"]).hexdigest(),
        "schema_sha256": hashlib.sha256(content["schema"]).hexdigest(),
        "command_sha256": hashlib.sha256(content["command"]).hexdigest(),
        "preflight_sha256": preflight_hash,
        "stdout_sha256": hashlib.sha256(content["stdout"]).hexdigest(),
        "stderr_sha256": hashlib.sha256(content["stderr"]).hexdigest(),
        "terminal_sha256": hashlib.sha256(content["terminal"]).hexdigest(),
        "trace_sha256": hashlib.sha256(content["trace"]).hexdigest(),
        "trace_path": paths["trace"],
        "physical_attempt_slug": "attempt-safe",
        "provider_artifact_paths": paths,
    }
    (provider_dir / filenames["receipt"]).write_text(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    service._finalize(
        run.run_id,
        "FAILED",
        {
            "run_id": run.run_id,
            "state": "FAILED",
            "provider_receipts": [receipt],
            "retained_artifacts": [],
            "claims": [],
            "sources": [],
            "evidence": [],
            "error": {"code": "FIXTURE", "message": "terminal fixture"},
        },
        lease.fencing_token,
    )

    artifacts = service.list_artifacts(run.run_id)["artifacts"]
    provider_artifacts = [
        item for item in artifacts if item["artifact_id"].startswith("provider-")
    ]
    assert len(provider_artifacts) == 11
    media_types = {item["artifact_id"].split("-", 2)[1]: item["media_type"] for item in provider_artifacts}
    assert media_types["authorization"] == "application/json"
    assert media_types["session_binding"] == "application/json"
    assert media_types["terminal"] == "application/json"
    prompt = next(
        item for item in provider_artifacts if item["artifact_id"].startswith("provider-prompt-")
    )
    assert base64.b64decode(
        service.read_artifact(run.run_id, prompt["artifact_id"])["data_base64"]
    ) == content["prompt"]
    assert service.verify_run(run.run_id)["valid"] is True


@pytest.mark.parametrize("tampered_kind", ["authorization", "session_binding"])
def test_live_provider_archive_rejects_tampered_identity_before_indexing(
    tmp_path: Path,
    tampered_kind: str,
) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"}, "owner", "codex"
    )
    run_root = catalog.archive(run.run_id).path
    provider_dir = run_root / "provider" / "attempt-safe"
    provider_dir.mkdir(parents=True)
    attempt_id = "attempt:branch:principal:1"
    session_id = str(uuid.uuid4())
    authorization_sha256 = "a" * 64
    authorization_grant_sha256 = "b" * 64
    authorization = {
        "campaign_id": "campaign-fixture",
        "authorization_sha256": authorization_sha256,
        "stage_id": "C0",
        "run_id": run.run_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
        "requested_model": "grok-4.6",
        "tool_contract": "WEB",
        "allowed_tools": ["WebSearch", "WebFetch"],
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
        "authorization_grant_path": "live-campaigns/fixture/grant.json",
        "authorization_grant_sha256": authorization_grant_sha256,
    }
    session_binding = {
        "run_id": run.run_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
        "resume": False,
        "tool_contract": "WEB",
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
    }
    if tampered_kind == "authorization":
        authorization["run_id"] = "rs_tampered"
    else:
        session_binding["session_id"] = str(uuid.uuid4())
    content = {
        "prompt": b"sealed prompt\n",
        "schema": b'{"type":"object"}',
        "command": b'["grok","--model","grok-4.6"]',
        "authorization": json.dumps(
            authorization, sort_keys=True, separators=(",", ":")
        ).encode("utf-8"),
        "session_binding": json.dumps(
            session_binding, sort_keys=True, separators=(",", ":")
        ).encode("utf-8"),
        "stdout": b'{"summary":"ok"}',
        "stderr": b"",
        "terminal": b'{"exit_code":0,"state":"completed"}',
        "trace": b"trace-fixture",
    }
    preflight_base = {
        "requested_model": "grok-4.6",
        "expected_backend_model": "grok-4.6-build",
        "available_aliases": ["grok-4.6"],
        "catalog_output_sha256": "0" * 64,
    }
    preflight_hash = hashlib.sha256(
        json.dumps(preflight_base, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    content["preflight"] = json.dumps(
        {**preflight_base, "sha256": preflight_hash},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    filenames = {
        "prompt": "prompt.md",
        "schema": "schema.json",
        "command": "command.json",
        "preflight": "preflight.json",
        "authorization": "authorization.json",
        "session_binding": "session-binding.json",
        "stdout": "stdout.json",
        "stderr": "stderr.txt",
        "terminal": "terminal.json",
        "trace": "trace.tar.gz",
        "receipt": "receipt.json",
    }
    paths = {kind: str(provider_dir / name) for kind, name in filenames.items()}
    for kind, raw in content.items():
        (provider_dir / filenames[kind]).write_bytes(raw)
    receipt = {
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "expected_backend_model": "grok-4.6-build",
        "resolved_model": "grok-4.6",
        "observed_backend_model": "grok-4.6-build",
        "session_id": session_id,
        "attempt_id": attempt_id,
        "tool_contract": "WEB",
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
        "campaign_id": "campaign-fixture",
        "authorization_sha256": authorization_sha256,
        "campaign_stage_id": "C0",
        "authorization_grant_sha256": authorization_grant_sha256,
        "prompt_sha256": hashlib.sha256(content["prompt"]).hexdigest(),
        "schema_sha256": hashlib.sha256(content["schema"]).hexdigest(),
        "command_sha256": hashlib.sha256(content["command"]).hexdigest(),
        "preflight_sha256": preflight_hash,
        "stdout_sha256": hashlib.sha256(content["stdout"]).hexdigest(),
        "stderr_sha256": hashlib.sha256(content["stderr"]).hexdigest(),
        "terminal_sha256": hashlib.sha256(content["terminal"]).hexdigest(),
        "trace_sha256": hashlib.sha256(content["trace"]).hexdigest(),
        "provider_artifact_paths": paths,
    }
    (provider_dir / filenames["receipt"]).write_text(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )

    with pytest.raises(ServiceError) as captured:
        service._index_controller_artifacts(
            run.run_id, {"provider_receipts": [receipt]}, run_root
        )
    assert captured.value.code == "PROVIDER_ARTIFACT_BINDING_MISMATCH"
    assert not any(
        row["artifact_id"].startswith("provider-")
        for row in service.list_artifacts(run.run_id)["artifacts"]
    )


def test_incomplete_provider_archive_fails_closed_but_is_sealed(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"}, "owner", "codex"
    )
    lease = catalog.acquire_lease(run.run_id, "incomplete-provider-test")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        client_id="codex",
        fencing_token=lease.fencing_token,
    )
    service._finalize(
        run.run_id,
        "COMPLETED",
        {
            "run_id": run.run_id,
            "state": "COMPLETED",
            "provider_receipts": [
                {
                    "provider": "grok-cli",
                    "attempt_id": "attempt:branch:principal:1",
                    "provider_artifact_paths": {},
                }
            ],
            "retained_artifacts": [],
            "claims": [],
            "sources": [],
            "evidence": [],
        },
        lease.fencing_token,
    )
    terminal = service.get_research(run.run_id)
    assert terminal["state"] == "FAILED"
    assert terminal["result"]["error"]["code"] == "PROVIDER_ARCHIVE_INCOMPLETE"
    assert service.verify_run(run.run_id)["valid"] is True


def test_live_provider_archive_rejects_any_unexpected_attempt_artifact(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"}, "owner", "codex"
    )
    artifact = catalog.archive(run.run_id).path / "provider" / "attempt" / "artifact"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"fixture")
    required = {
        "prompt",
        "schema",
        "command",
        "preflight",
        "authorization",
        "session_binding",
        "stdout",
        "stderr",
        "terminal",
        "trace",
        "receipt",
    }
    paths = {name: str(artifact) for name in required | {"unexpected"}}

    with pytest.raises(ServiceError, match="unexpected attempt artifacts"):
        service._index_controller_artifacts(
            run.run_id,
            {
                "retained_artifacts": [],
                "provider_receipts": [
                    {
                        "provider": "grok-cli",
                        "attempt_id": "attempt:branch:principal:1",
                        "provider_artifact_paths": paths,
                    }
                ],
            },
            catalog.archive(run.run_id).path,
        )


def _utf8_json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def test_terminal_get_research_stays_under_64kb_and_points_at_the_brief(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A ~400 KB sealed record must not ride along in get_research.

    The client reaches the brief in two MCP calls: get_research, then
    read_resource on the brief URI from that response. The record stays
    reachable a page at a time and is still checked against the seal.
    """

    from research_swarm.mcp_server import MCP_INSTRUCTIONS
    from tests.test_dynamic_controller import claim, output, source

    assert "brief" in MCP_INSTRUCTIONS.casefold()
    assert "read_resource" in MCP_INSTRUCTIONS
    assert len(MCP_INSTRUCTIONS) <= 500

    fat = "finding " * 60_000  # ~480 KB of claim text, no question prose
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=Catalog(tmp_path),
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider(
            [
                output(
                    sources=[
                        source(
                            "source-a",
                            "https://example.com/primary",
                            kind="material",
                            authority="primary_repository",
                            access_state="retrieved",
                        )
                    ],
                    claims=[
                        claim(
                            "claim-a",
                            "source-a",
                            fat,
                            "short retained quote",
                        )
                    ],
                    stop_reason="No novel useful next action remains.",
                )
            ]
        ),
    )
    started = service.start_research(
        {
            "question": "q",
            "search_plan": {"default": "web_first"},
            "deliverable": "d",
            "preset": {
                "preset_id": "everyday-decision",
                "version": "9.9.9",
                "content_sha256": "ab" * 32,
            },
        },
        idempotency_key="issue-229-bounded-get",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    run_id = started["run_id"]
    record_file = (
        service.catalog.archive(run_id).path / "final" / "research-record.v1.json"
    )
    assert record_file.is_file()
    assert record_file.stat().st_size >= 400_000

    terminal = service.get_research(run_id)
    assert terminal["state"] == "COMPLETED"
    assert "research_record" not in terminal
    assert _utf8_json_bytes(terminal) < 64 * 1024
    assert terminal["record_seal"]["seal_digest_state"] == "MATCHED"
    summary = terminal["research_summary"]
    assert set(summary["ledger_counts"]) >= {"adopted", "follow_up", "unknown"}
    assert "stop_reason" in summary
    assert "confidence" in summary
    assert isinstance(summary["decision"], str)
    artifacts = terminal["artifacts"]
    assert artifacts["brief"]["uri"] == f"research://runs/{run_id}/artifacts/brief-md"
    assert artifacts["report"]["uri"] == f"research://runs/{run_id}/artifacts/report-md"
    assert artifacts["record"]["uri"] == (
        f"research://runs/{run_id}/artifacts/research-record-v1"
    )
    assert service.verify_run(run_id)["valid"] is True

    assert main(["--root", str(tmp_path), "get", run_id], service=service) == 0
    cli_out = capsys.readouterr().out
    assert len(cli_out.encode("utf-8")) < 64 * 1024
    cli_payload = json.loads(cli_out)
    assert "research_record" not in cli_payload
    assert cli_payload["artifacts"]["brief"]["uri"] == artifacts["brief"]["uri"]

    server = create_server(service=service)  # type: ignore[arg-type]
    got = asyncio.run(server.call_tool("get_research", {"run_id": run_id}))
    assert got.is_error is False
    body = got.structured_content
    assert body is not None
    assert _utf8_json_bytes(body) < 64 * 1024
    brief_uri = body["artifacts"]["brief"]["uri"]
    contents = asyncio.run(server.read_resource(brief_uri))
    brief = list(contents)[0].content
    assert isinstance(brief, str)
    assert brief.startswith("# Brief")

    record_contents = asyncio.run(server.read_resource(artifacts["record"]["uri"]))
    record_body = list(record_contents)[0].content
    assert isinstance(record_body, str)
    record_bytes = record_body.encode("utf-8")
    assert len(record_bytes) == record_file.stat().st_size
    assert json.loads(record_bytes)["schema_version"] == "research-record.v1"
    page = service.read_artifact(run_id, "research-record-v1", offset=0, length=1024)
    assert page["eof"] is False
    assert base64.b64decode(page["data_base64"]) == record_bytes[:1024]
