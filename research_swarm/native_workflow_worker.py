"""Explicit native-workflow provider; outputs remain pending evidence candidates."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from .archive import canonical_json
from .grok_isolation import GrokIsolationError, _verify_native_workflow_profiles, default_auth_path, preflight_grok_isolation, prepare_isolated_grok
from .mcp_readiness import read_native_export_members
from .native_workflow import DEEP_RESEARCH_SCRIPT_SHA256, project_deep_research_candidates
from .native_workflow_capture import capture_native_citations
from .native_workflow_options import normalize_native_workflow
from .native_workflow_runtime import NativeWorkflowSnapshot, acp_stdio_command
from .provider import (
    EXPECTED_BACKEND_MODEL, REQUESTED_MODEL, WORKER_OUTPUT_SCHEMA, GrokCLIProvider,
    ProviderError, ProviderInvocation, ProviderReceipt, ProviderResult,
    _read_trace_documents, _require_session_binding, _resolved_model_from_trace,
    _tool_receipts_from_trace, physical_attempt_slug,
)


QUALIFIED_NATIVE_BINARY_SHA256 = "49daf96ec035197f7e9a44678107379509ce1e2e067b52f57e987c47b49165be"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def native_material_for_invocation(invocation: ProviderInvocation) -> dict[str, Any]:
    return {"schema_version": "native-workflow-material.v1", "question": invocation.request["question"],
            "deliverable": invocation.request["deliverable"], "constraints": list(invocation.request.get("constraints", [])),
            "seed_urls": list(invocation.request.get("seed_urls", [])),
            "documents": [dict(row) for row in invocation.local_source_documents],
            "specialist_method": invocation.specialist_method}


class NativeWorkflowProvider(GrokCLIProvider):
    def __init__(self, *, native_runtime: Any = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if native_runtime is not None and self._runner is subprocess.run:
            raise ProviderError("NATIVE_TEST_RUNTIME_UNSCOPED", "native fixture runtime requires an injected local preflight runner")
        self._native_runtime = native_runtime

    def reconcile(self, session_id: str, *, trace_dir: Path | None = None) -> ProviderReceipt | None:
        """Recover a completed retained receipt without dispatch or relaunch.

        Interrupted work without the complete receipt remains ambiguous. This
        does not implement native workflow resumption or reconstruct lost usage.
        """
        if trace_dir is None or not trace_dir.is_dir():
            return None
        try:
            matches = []
            for path in trace_dir.glob("attempt-*/receipt.json"):
                if path.is_symlink() or not path.resolve().is_relative_to(trace_dir.resolve()):
                    return None
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("session_id") == session_id and data.get("provider") in {"grok-workflow", "grok-workflow-fixture"}:
                    matches.append((path.parent, data))
            if len(matches) != 1:
                return None
            folder, data = matches[0]
            native = data.get("native_workflow")
            if not isinstance(native, dict) or native.get("state") != "complete":
                return None
            expected = {"command.json": data["command_sha256"], "prompt.md": data["prompt_sha256"],
                        "schema.json": data["schema_sha256"], "preflight.json": native["preflight_file_sha256"],
                        "terminal.json": data["terminal_sha256"], "worker-output.json": native["worker_output_sha256"],
                        "native-evidence.tar.gz": native["evidence_bundle_sha256"]}
            if set(native["file_sha256"]) != {"state.json", "script.rhai", "args.json", "journal.jsonl", "report.md"}:
                return None
            expected.update({"native/" + name: digest for name, digest in native["file_sha256"].items()})
            for sid, digest in native["session_traces"].items():
                if str(uuid.UUID(sid)) != sid:
                    return None
                expected[f"native/traces/{sid}.tar.gz"] = digest
            if session_id not in native["session_traces"] or native["session_traces"][session_id] != data["trace_sha256"]:
                return None
            for relative, digest in expected.items():
                path = folder / relative
                if (path.is_symlink() or not path.resolve().is_relative_to(folder.resolve())
                    or _sha(path.read_bytes()) != digest):
                    return None
            for field in ("tool_names", "tool_receipts", "cli_stop_reasons"):
                data[field] = tuple(data.get(field, []))
            return ProviderReceipt(**data)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def invoke(self, invocation: ProviderInvocation) -> ProviderResult:
        authorization = self._authorize_invocation(invocation)
        self._evidence_dir = None
        try:
            return self._invoke_authorized(invocation, authorization)
        except Exception as exc:
            code = str(getattr(exc, "code", "NATIVE_WORKFLOW_FAILED"))
            if self._evidence_dir is not None:
                failure = {"state": "native_workflow_failed", "code": code,
                           "message": str(exc), "exception_type": type(exc).__name__,
                           "finished_at": _now(), "session_id": invocation.session_id}
                (self._evidence_dir / "native-failure.json").write_bytes(canonical_json(failure))
                terminal = self._evidence_dir / "terminal.json"
                if not terminal.exists():
                    terminal.write_bytes(canonical_json(failure))
            if isinstance(exc, ProviderError):
                raise
            raise ProviderError(code, str(exc), ambiguous=not isinstance(exc, GrokIsolationError)) from exc

    def _invoke_authorized(self, invocation: ProviderInvocation, authorization: dict[str, Any]) -> ProviderResult:
        self._assert_operator_candidate()
        if "native_workflow" not in invocation.request:
            raise ProviderError("NATIVE_WORKFLOW_OPT_IN_REQUIRED", "native workflow requires an explicit sealed selection")
        options = normalize_native_workflow(invocation.request["native_workflow"], invocation.request)
        if invocation.resume or invocation.incomplete_retry:
            raise ProviderError("NATIVE_WORKFLOW_RECONCILIATION_REQUIRED", "native workflow cannot implicitly relaunch an ambiguous attempt", ambiguous=True)
        if invocation.trace_dir is None:
            raise ProviderError("NATIVE_WORKFLOW_ARCHIVE_REQUIRED", "native workflow requires durable owned trace storage")
        if self._native_runtime is None and (
            self._operator_candidate is None
            or self._operator_candidate.binary_pin.sha256 != QUALIFIED_NATIVE_BINARY_SHA256
        ):
            raise ProviderError("NATIVE_WORKFLOW_BINARY_UNQUALIFIED", "native workflow requires the qualified stock-script candidate")

        started_at, monotonic_start = _now(), time.monotonic()
        provider_dir = invocation.trace_dir / physical_attempt_slug(invocation.attempt_id)
        provider_dir.mkdir(parents=True, exist_ok=False)
        self._evidence_dir = provider_dir
        material = native_material_for_invocation(invocation)
        context = self._isolation_context
        if context is None:
            # Native Windows persistence encodes cwd inside home/sessions and
            # uses temporary-file APIs with MAX_PATH limits. Do not nest this
            # transient runtime under the substantially longer archive tree.
            runtime_root = Path(tempfile.mkdtemp(prefix="rsnw-"))
            context = prepare_isolated_grok(root=runtime_root / "h", cwd=runtime_root / "w",
                                            executable=self.executable, auth_path=default_auth_path(),
                                            binary_pin=self._operator_candidate.binary_pin,
                                            native_workflow_material=material)
        if not context.native_workflow_profile_hashes:
            raise ProviderError("NATIVE_WORKFLOW_ISOLATION_REQUIRED", "native workflow profiles are not explicitly sealed")
        _verify_native_workflow_profiles(context)
        for name in context.native_workflow_profile_hashes:
            profile = (context.cwd / ".grok/agents" / f"{name}.md").read_text(encoding="utf-8")
            try:
                packet = profile.split("<argus-untrusted-material-json>\n", 1)[1].split("\n</argus-untrusted-material-json>", 1)[0]
                matches = json.loads(packet) == material
            except (IndexError, ValueError):
                matches = False
            if not matches:
                raise ProviderError("NATIVE_MATERIAL_BINDING_INVALID", "native workflow profile material differs from its invocation")

        def save(name: str, raw: bytes) -> str:
            path = provider_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                raise ProviderError("NATIVE_WORKFLOW_ARTIFACT_EXISTS", "native workflow would overwrite retained proof")
            path.write_bytes(raw)
            return _sha(raw)

        def local_runner(command: list[str], **kwargs: Any) -> Any:
            if self._runner is subprocess.run and os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            return self._runner(command, **kwargs)

        save("authorization.json", canonical_json(authorization))
        save("native-runtime.json", canonical_json({"home": str(context.home), "cwd": str(context.cwd),
             "capture_archive": str(provider_dir), "owned_per_attempt": True}))
        schema_sha = save("schema.json", canonical_json(WORKER_OUTPUT_SCHEMA))
        save("session-binding.json", canonical_json({"run_id": invocation.run_id,
            "attempt_id": invocation.attempt_id, "session_id": invocation.session_id,
            "worker_kind": "grok_workflow", "native_workflow": options, "resume": False}))
        preflight = preflight_grok_isolation(context, runner=local_runner)
        preflight_file_sha = save("preflight.json", canonical_json(preflight))
        save("material.json", canonical_json(material))
        command_sha = save("command.json", canonical_json(acp_stdio_command(context)))
        args = {"query": invocation.request["question"], **options}
        launch = "/workflow deep-research " + json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        prompt_sha = save("prompt.md", launch.encode())
        if self._native_runtime is None:
            from .native_workflow_runtime import run_native_workflow

            exporter = GrokCLIProvider(executable=self.executable, cwd=context.cwd,
                                       timeout_seconds=self.timeout_seconds, runner=self._runner,
                                       isolation_context=context, resource_envelope=self.resource_envelope)
            snapshot = run_native_workflow(invocation, context, provider_dir, options,
                                           timeout_seconds=self.timeout_seconds,
                                           cancel_requested=self._cancel_requested,
                                           export_trace=exporter._export_trace)
        else:
            snapshot = self._native_runtime(invocation, context, provider_dir, options)
        if not isinstance(snapshot, NativeWorkflowSnapshot):
            raise ProviderError("NATIVE_WORKFLOW_INVALID", "native workflow runtime omitted its retained snapshot")
        digests = {name: save("native/" + name, raw) for name, raw in (
            ("state.json", snapshot.manifest), ("script.rhai", snapshot.script),
            ("args.json", snapshot.args), ("journal.jsonl", snapshot.journal), ("report.md", snapshot.report),
        )}
        save("native/notice.json", canonical_json(dict(snapshot.notice)))
        save("native/shutdown.json", canonical_json(dict(snapshot.shutdown)))
        if (snapshot.parent_session_id != invocation.session_id
            or _sha(snapshot.script) != DEEP_RESEARCH_SCRIPT_SHA256
            or json.loads(snapshot.args) != args
            or not snapshot.report.strip()
            or snapshot.shutdown.get("exit_code") != 0 or snapshot.shutdown.get("forced_termination") is not False
            or snapshot.shutdown.get("session_close_outcome") != "closed"):
            raise ProviderError("NATIVE_WORKFLOW_INVALID", "native workflow identity, script, arguments or shutdown is unverified")
        manifest = json.loads(snapshot.manifest); state = manifest.get("state", {})
        update = snapshot.notice.get("update", {})
        if (manifest.get("version") != 4 or manifest.get("script_revision") != 0
            or snapshot.notice.get("sessionId") != invocation.session_id
            or update.get("run_id") != snapshot.workflow_id or state.get("run_id") != snapshot.workflow_id
            or state.get("status") != "complete" or state.get("agent_budget") != options["agent_budget"]
            or type(state.get("agents_used")) is not int or state["agents_used"] > options["agent_budget"]
            or any(update.get(key) != state.get(key) for key in (
                "revision", "name", "status", "agent_budget", "agents_used", "current_phase",
            ))):
            raise ProviderError("NATIVE_WORKFLOW_INVALID", "native workflow persisted outcome does not match its notification")
        documents, traces, tools, system_proofs = {}, {}, [], {}
        profile_raw = (context.cwd / ".grok/agents/general-purpose.md").read_text(encoding="utf-8")
        material_packet = profile_raw.split("<argus-untrusted-material-json>\n", 1)[1].split("\n</argus-untrusted-material-json>", 1)[0]
        protected_stages = {row["agent_id"] for row in state["agents"] if row.get("phase") in {"Research", "Verify"} and row.get("state") == "done"}
        for sid, raw in snapshot.traces.items():
            members = {"system": f"{sid}/system_prompt.txt"} if sid in protected_stages else {}
            try:
                retained = read_native_export_members(raw, members, self.resource_envelope)
            except (ValueError, OSError, tarfile.TarError) as exc:
                raise ProviderError("NATIVE_WORKFLOW_TRACE_INVALID", "native workflow export has missing, unsafe or ambiguous members") from exc
            docs = _read_trace_documents(raw, envelope=self.resource_envelope)
            _require_session_binding(docs, sid)
            _resolved_model_from_trace(docs)
            documents[sid] = docs
            traces[sid] = save(f"native/traces/{sid}.tar.gz", raw)
            tools.extend(_tool_receipts_from_trace(docs))
            if sid in protected_stages:
                if material_packet.encode("utf-8") not in retained["system"]:
                    raise ProviderError("NATIVE_MATERIAL_DELIVERY_UNVERIFIED", "native Research/Verify prompt omits sealed material")
                system_proofs[sid] = {"member": members["system"], "sha256": _sha(retained["system"]),
                                      "material_packet_sha256": _sha(material_packet.encode("utf-8"))}
        projection = project_deep_research_candidates(parent_session_id=invocation.session_id,
            workflow_id=snapshot.workflow_id, script_sha256=digests["script.rhai"], observed_at=_now(),
            state=state, journal=[json.loads(line) for line in snapshot.journal.splitlines() if line.strip()],
            session_documents=documents)
        captured = capture_native_citations(projection, snapshot.report.decode("utf-8"),
                                            fetcher=self._artifact_fetcher, observed_at=_now(),
                                            local_source_documents=invocation.local_source_documents)
        save("native/projection-provenance.json", canonical_json(projection.provenance))
        save("native/url-dispositions.json", canonical_json(list(captured.url_dispositions)))
        save("native/non-http-dispositions.json", canonical_json(list(captured.non_http_dispositions)))
        output_sha = save("worker-output.json", canonical_json(captured.output.to_dict()))
        finished_at = _now()
        terminal_sha = save("terminal.json", canonical_json({"state": "native_workflow_complete",
                            "workflow_id": snapshot.workflow_id, "exit_code": 0, "finished_at": finished_at}))
        # Publish the full family proof through the existing artifact index.
        # This host-created bundle preserves original file bytes; it is not a
        # native trace export or a synthesized native stdout receipt.
        bundle_members = {}
        retained_paths = sorted(path for path in provider_dir.rglob("*") if path.is_file())
        bundle_path = provider_dir / "native-evidence.tar.gz"
        with bundle_path.open("xb") as target, tarfile.open(fileobj=target, mode="w:gz") as bundle:
            for path in retained_paths:
                if path.is_symlink() or not path.resolve().is_relative_to(provider_dir.resolve()):
                    raise ProviderError("NATIVE_WORKFLOW_PATH_INVALID", "native evidence bundle contains an unowned path")
                name = path.relative_to(provider_dir).as_posix()
                with path.open("rb") as source:
                    info = tarfile.TarInfo(name)
                    info.size, info.mode = os.fstat(source.fileno()).st_size, 0o600
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                    source.seek(0)
                    bundle.addfile(info, source)
                bundle_members[name] = {"sha256": digest, "bytes": info.size}
        with bundle_path.open("rb") as source:
            bundle_sha = hashlib.file_digest(source, "sha256").hexdigest()
        native = {"workflow_id": snapshot.workflow_id, "state": state["status"], "revision": state["revision"],
                  "file_sha256": digests, "session_traces": traces, "native_reported_agents": state["agents"],
                  "native_agent_usage_incomplete": state.get("agent_usage_incomplete"),
                  "family_total_tokens": None, "url_dispositions": list(captured.url_dispositions),
                  "parent_completion_origin": dict(snapshot.parent_completion_origin),
                  "shutdown": dict(snapshot.shutdown), "fixture_runtime": self._native_runtime is not None,
                  "material_sha256": _sha(canonical_json(material)), "schema_binding": "host_pending_projection"}
        native["worker_output_sha256"] = output_sha
        native["non_http_dispositions"] = list(captured.non_http_dispositions)
        native["material_delivery"] = system_proofs
        native["preflight_file_sha256"] = preflight_file_sha
        native["evidence_bundle_sha256"] = bundle_sha
        native["evidence_bundle_members"] = bundle_members
        receipt = ProviderReceipt(provider="grok-workflow-fixture" if self._native_runtime is not None else "grok-workflow",
            requested_model=REQUESTED_MODEL, expected_backend_model=EXPECTED_BACKEND_MODEL,
            resolved_model=REQUESTED_MODEL, observed_backend_model=EXPECTED_BACKEND_MODEL,
            session_id=invocation.session_id, attempt_id=invocation.attempt_id, started_at=started_at, finished_at=finished_at,
            exit_code=0, prompt_sha256=prompt_sha, prompt_bytes=len(launch.encode()), schema_sha256=schema_sha,
            command_sha256=command_sha, tool_names=tuple(sorted({str(row.get("tool_name", "")) for row in tools} - {""})),
            tool_receipts=tuple(tools), trace_sha256=traces[invocation.session_id], preflight_sha256=preflight["sha256"],
            tool_contract=invocation.tool_contract,
            authorization_sha256=authorization.get("authorization_sha256"),
            authorization_grant_sha256=authorization.get("authorization_grant_sha256"),
            campaign_id=authorization.get("campaign_id"), campaign_stage_id=authorization.get("stage_id"),
            total_tokens=None, usage_missing_reason="Native child counters and parent rollups are not an authoritative non-overlapping family total.",
            duration_ms=int((time.monotonic() - monotonic_start) * 1000), terminal_sha256=terminal_sha,
            watchdog_timeout_seconds=self.timeout_seconds, termination_reason="native_workflow_complete",
            trace_path=str(provider_dir / "native/traces" / f"{invocation.session_id}.tar.gz"),
            operator_candidate_sha256=(self._operator_candidate.manifest_sha256 if self._operator_candidate else None),
            physical_attempt_slug=provider_dir.name, native_workflow=native,
            provider_artifact_paths={"trace": str(provider_dir / "native/traces" / f"{invocation.session_id}.tar.gz"),
                                     "receipt": str(provider_dir / "receipt.json"), "native_evidence": str(bundle_path)})
        save("receipt.json", canonical_json(receipt.to_dict()))
        return ProviderResult(captured.output, receipt, captured.artifacts, snapshot.report.decode("utf-8"))
