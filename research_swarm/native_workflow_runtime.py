"""One stock workflow over ACP; Grok owns all child execution and scheduling."""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
import uuid

import acp

from .grok_isolation import GrokIsolationContext, _is_reparse_or_symlink
from .provider import DEFAULT_AUXILIARY_TIMEOUT_SECONDS, ProviderError, ProviderInvocation, ResourceEnvelope
from .native_workflow_transport import WorkflowACPClient, close_native_process


@dataclass(frozen=True)
class NativeWorkflowSnapshot:
    parent_session_id: str
    workflow_id: str
    notice: Mapping[str, Any]
    manifest: bytes
    script: bytes
    args: bytes
    journal: bytes
    report: bytes
    traces: Mapping[str, bytes]
    shutdown: Mapping[str, Any]
    parent_completion_origin: Mapping[str, Any]


def acp_stdio_command(context: GrokIsolationContext) -> list[str]:
    return [str(context.executable), "--no-auto-update", "--sandbox", "read-only",
            "--permission-mode", "dontAsk", "agent", "--model", "grok-4.6",
            "--agent-profile", str(context.cwd / ".grok/agents/argus-native-driver.md"),
            "--no-leader", "stdio"]


def _native_fs_path(path: Path) -> Path:
    """Use Windows extended paths only for host filesystem observation.

    Native session storage includes an encoded cwd, which can exceed MAX_PATH
    even when the owned home itself is short. ACP cwd/profile strings retain
    their original spelling so native session identity does not change.
    """
    if os.name != "nt":
        return path
    absolute = str(path.absolute())
    if absolute.startswith("\\\\?\\"):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def _owned(path: Path, root: Path) -> Path:
    path, root = _native_fs_path(path), _native_fs_path(root)
    resolved, root = path.resolve(), root.resolve()
    if not resolved.is_relative_to(root):
        raise ProviderError("NATIVE_WORKFLOW_PATH_INVALID", "native workflow artifact escaped its owned root")
    cursor = path.absolute()
    while cursor != root:
        if _is_reparse_or_symlink(cursor):
            raise ProviderError("NATIVE_WORKFLOW_PATH_INVALID", "native workflow artifact has a reparse point")
        if cursor.parent == cursor:
            raise ProviderError("NATIVE_WORKFLOW_PATH_INVALID", "native workflow artifact has no owned lexical parent")
        cursor = cursor.parent
    return resolved


def native_session_dir(home: Path, session_id: str) -> Path:
    try:
        if str(uuid.UUID(session_id)) != session_id:
            raise ValueError("noncanonical UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderError("NATIVE_SESSION_IDENTITY_INVALID", "native session ID is not canonical") from exc
    root = _native_fs_path(home / "sessions")
    candidates = [path for path in [root / session_id, *root.glob(f"*/{session_id}")] if path.is_dir()]
    if len(candidates) != 1:
        raise ProviderError("NATIVE_SESSION_IDENTITY_INVALID", "native session directory is missing or ambiguous")
    found = _owned(candidates[0], home)
    # Preserve the existing short local-path representation for callers.
    if os.name == "nt" and str(found).startswith("\\\\?\\") and len(str(found)) < 252:
        value = str(found)
        return Path("\\\\" + value[8:] if value.startswith("\\\\?\\UNC\\") else value[4:])
    return found


def native_outcome_manifest(notice: Mapping[str, Any], read_snapshot: Callable[[], bytes]) -> Any:
    """Defer native state-file observation until the workflow notifies an outcome.

    Its Windows writer removes then renames state.json. Opening that live file
    can make the native reservation fail. ACP notifications supply live status;
    persisted bytes still have to match before terminal capture is accepted.
    """
    if notice.get("update", {}).get("status") not in {
        "complete", "failed", "cancelled", "interrupted", "budget_limited",
    }:
        return None
    return json.loads(read_snapshot())


def native_terminal_origin(
    manifest: Mapping[str, Any], notice: Mapping[str, Any], events: list[Mapping[str, Any]], *,
    parent_session_id: str, workflow_id: str, agent_budget: int, client_prompt_ids: set[str],
) -> dict[str, Any] | None:
    """Reuse the qualified notification/state/origin gates at the provider seam.

    A launch RPC response and inter-phase silence do not enter this predicate.
    A newer persisted revision waits for its matching notification; it cannot
    be adopted as the older notification's snapshot.
    """
    state, update = manifest.get("state", {}), notice.get("update", {})
    if (re.fullmatch(r"wf_[0-9a-f]{32}", workflow_id) is None
        or manifest.get("version") != 4 or manifest.get("script_revision") != 0
        or notice.get("sessionId") != parent_session_id
        or state.get("run_id") != workflow_id or update.get("run_id") != workflow_id
        or state.get("agent_budget") != agent_budget
        or state.get("journal_path") != f"workflows/{workflow_id}/journal.jsonl"
        or type(state.get("agents_used")) is not int or not 0 <= state["agents_used"] <= agent_budget):
        raise ProviderError("NATIVE_WORKFLOW_IDENTITY_INVALID", "native workflow state, owner or budget is unproved")
    if state.get("revision") != update.get("revision"):
        return None
    if any(state.get(key) != update.get(key) for key in ("name", "status", "agent_budget", "agents_used", "current_phase")):
        raise ProviderError("NATIVE_WORKFLOW_IDENTITY_INVALID", "native workflow notification conflicts with persisted state")
    if state.get("status") not in {"complete", "failed", "cancelled", "interrupted", "budget_limited"}:
        return None
    if any(row.get("state") not in {"done", "cancelled", "failed"} for row in state.get("agents", [])):
        return None
    prompt_id = f"workflow-completed-{workflow_id}-{state['revision']}"
    if prompt_id in client_prompt_ids:
        raise ProviderError("NATIVE_PARENT_ORIGIN_INVALID", "native workflow completion came from a client prompt")
    bindings = [(index, row) for index, row in enumerate(events)
                if row.get("type") == "prompt_identity_bound" and row.get("prompt_id") == prompt_id]
    if not bindings:
        return None
    if len(bindings) != 1:
        raise ProviderError("NATIVE_PARENT_ORIGIN_INVALID", "native workflow completion binding is ambiguous")
    index, bound = bindings[0]
    if bound.get("session_id") != parent_session_id or type(bound.get("prompt_index")) is not int:
        raise ProviderError("NATIVE_PARENT_ORIGIN_INVALID", "native workflow completion has a foreign parent")
    active = False
    for row in events:
        if row.get("type") == "turn_started":
            active = True
        elif row.get("type") == "turn_ended":
            active = False
    following = events[index + 1:]
    if active or not any(row.get("type") == "turn_ended" for row in following):
        return None
    if any(row.get("type") == "turn_started" for row in following):
        raise ProviderError("NATIVE_PARENT_ORIGIN_INVALID", "native workflow completion turn is ambiguous")
    try:
        stamp = datetime.fromisoformat(bound["ts"].replace("Z", "+00:00"))
        history = [datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
                   for row in state.get("history", []) if row.get("at")]
        if not history or max(history) > stamp:
            raise ValueError("completion precedes native outcome")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ProviderError("NATIVE_PARENT_ORIGIN_INVALID", "native workflow completion clock is unproved") from exc
    return {"origin": "native_workflow_completion", "session_id": parent_session_id,
            "workflow_id": workflow_id, "revision": state["revision"], "prompt_id": prompt_id,
            "prompt_index": bound["prompt_index"], "bound_at": bound["ts"], "client_keepalive": False}


def run_native_workflow(
    invocation: ProviderInvocation, context: GrokIsolationContext, provider_dir: Path,
    options: Mapping[str, int], *, timeout_seconds: float,
    cancel_requested: Callable[[], bool] | None, export_trace: Callable[..., Any],
) -> NativeWorkflowSnapshot:
    return asyncio.run(_run(invocation, context, provider_dir, options,
                            timeout_seconds=timeout_seconds, cancel_requested=cancel_requested,
                            export_trace=export_trace))


async def _run(
    invocation: ProviderInvocation, context: GrokIsolationContext, provider_dir: Path,
    options: Mapping[str, int], *, timeout_seconds: float,
    cancel_requested: Callable[[], bool] | None, export_trace: Callable[..., Any],
) -> NativeWorkflowSnapshot:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    envelope = ResourceEnvelope()
    client = WorkflowACPClient(invocation.session_id)
    client_prompt_ids: set[str] = set()
    workflow_id: str | None = None
    stopped = False
    snapshot: NativeWorkflowSnapshot | None = None

    def read(path: Path) -> bytes:
        path = _owned(path, context.home)
        if not path.is_file() or path.stat().st_size > envelope.max_trace_member_bytes:
            raise ProviderError("NATIVE_WORKFLOW_CAPTURE_INVALID", "native workflow artifact is missing or exceeds its integrity envelope")
        return path.read_bytes()

    def events(parent: Path) -> list[Mapping[str, Any]]:
        path = parent / "events.jsonl"
        if not path.exists():
            return []
        raw = read(path)
        # A concurrently appended last line is not a completed observation.
        if raw and not raw.endswith(b"\n"):
            return []
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    def record(name: str, value: Any) -> None:
        path = provider_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    async def rpc(awaitable: Any, *, cleanup: bool = False) -> Any:
        remaining = DEFAULT_AUXILIARY_TIMEOUT_SECONDS if cleanup else min(
            DEFAULT_AUXILIARY_TIMEOUT_SECONDS, max(0.001, deadline - loop.time()),
        )
        result = await asyncio.wait_for(awaitable, remaining)
        client.raise_if_invalid()
        return result

    async def prompt(text: str, *, cleanup: bool = False) -> Any:
        response = await rpc(conn.prompt(session_id=invocation.session_id,
                                        prompt=[acp.text_block(text)]), cleanup=cleanup)
        value = response.model_dump(mode="json", by_alias=True, exclude_none=True)
        pid = value.get("_meta", {}).get("promptId")
        if isinstance(pid, str):
            client_prompt_ids.add(pid)
        with (provider_dir / "native-controls.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"command": text, "response": value}) + "\n")
        return response

    async def export_family(state: Mapping[str, Any]) -> dict[str, bytes]:
        identifiers = [invocation.session_id, *[row["agent_id"] for row in state["agents"]]]
        if len(identifiers) != len(set(identifiers)):
            raise ProviderError("NATIVE_WORKFLOW_IDENTITY_INVALID", "native workflow session family has duplicate owners")
        traces: dict[str, bytes] = {}
        for sid in identifiers:
            native_session_dir(context.home, sid)
            target = provider_dir / "native-exports" / f"{sid}.tar.gz"
            target.parent.mkdir(parents=True, exist_ok=True)
            result = await asyncio.to_thread(export_trace, sid, target, env=context.child_env())
            record(f"native-exports/{sid}.export.json", {"exit_code": result.returncode,
                   "stdout_sha256": hashlib.sha256((result.stdout or "").encode()).hexdigest(),
                   "stderr_sha256": hashlib.sha256((result.stderr or "").encode()).hexdigest()})
            if result.returncode != 0 or not target.is_file() or target.stat().st_size > envelope.max_trace_compressed_bytes:
                raise ProviderError("NATIVE_WORKFLOW_EXPORT_FAILED", "native workflow child trace export failed", ambiguous=True,
                                    details={"session_id": sid, "export_exit_code": result.returncode})
            traces[sid] = target.read_bytes()
        return traces

    command = acp_stdio_command(context)
    process_options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt"
                       else {"start_new_session": True})
    with (provider_dir / "stderr.txt").open("wb") as stderr, (provider_dir / "acp-messages.decoded.jsonl").open("w", encoding="utf-8") as wire:
        process = await asyncio.create_subprocess_exec(*command, cwd=context.cwd, env=context.child_env(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=stderr, **process_options)

        def observe(event: Any) -> None:
            wire.write(json.dumps({"direction": event.direction.value, "message": event.message}, ensure_ascii=False) + "\n")
            wire.flush()

        conn = acp.connect_to_agent(client, process.stdin, process.stdout, observers=[observe])
        try:
            initialized = await rpc(conn.initialize(protocol_version=1))
            record("native-initialize.json", initialized.model_dump(mode="json", by_alias=True, exclude_none=True))
            created = await rpc(conn.new_session(cwd=str(context.cwd), mcp_servers=[],
                sessionId=invocation.session_id, modelId="grok-4.6", startupHints={"nonInteractive": True}))
            created_value = created.model_dump(mode="json", by_alias=True, exclude_none=True)
            record("native-session-new.json", created_value)
            if created.session_id != invocation.session_id:
                raise ProviderError("NATIVE_SESSION_IDENTITY_INVALID", "native workflow did not honor its preassigned session ID")
            parent = native_session_dir(context.home, invocation.session_id)
            summary = json.loads(read(parent / "summary.json"))
            if (summary.get("agent_name") != "argus-native-driver" or summary.get("sandbox_profile") != "read-only"
                or summary.get("current_model_id") not in {"grok-4.6", "grok-4.6-build"}):
                raise ProviderError("NATIVE_WORKFLOW_ADMISSION_FAILED", "native workflow parent profile/sandbox/model is unproved")
            while client.catalog is None and loop.time() < deadline:
                await asyncio.sleep(0.05)
                client.raise_if_invalid()
            catalog = (client.catalog or {}).get("update", {})
            names = {row.get("name") for row in catalog.get("availableCommands", [])}
            tools = catalog.get("_meta", {}).get("tools")
            allowed = {"workflow", "spawn_subagent", "kill_command_or_subagent", "get_command_or_subagent_output",
                       "wait_commands_or_subagents", "search_tool", "use_tool", "web_search", "web_fetch"}
            if (not {"workflow", "deep-research"} <= names or not isinstance(tools, list)
                or not all(isinstance(tool, str) for tool in tools) or len(tools) != len(set(tools))
                or not {"workflow", "spawn_subagent"} <= set(tools) or not set(tools) <= allowed):
                raise ProviderError("NATIVE_WORKFLOW_ADMISSION_FAILED", "native workflow command/tool scope is unproved")
            record("native-admission.json", {"session_id": invocation.session_id, "parent_summary": summary,
                   "catalog": client.catalog, "pre_prompt_passed": True})
            args = {"query": invocation.request["question"], **options}
            if cancel_requested and cancel_requested():
                raise ProviderError("PROVIDER_CANCELLED", "native workflow was cancelled before launch")
            await prompt("/workflow deep-research " + json.dumps(args, ensure_ascii=False, separators=(",", ":")))
            while True:
                client.raise_if_invalid()
                if process.returncode is not None:
                    raise ProviderError("NATIVE_WORKFLOW_TRANSPORT_EXIT", "native workflow transport exited before capture", ambiguous=True,
                                        details={"exit_code": process.returncode})
                notice = client.latest
                if notice:
                    workflow_id = notice["update"]["run_id"]
                    should_stop = ((cancel_requested and cancel_requested()) or loop.time() >= deadline
                                   or notice["update"].get("status") == "paused")
                    if should_stop and not stopped:
                        await prompt("/workflow stop " + workflow_id, cleanup=True)
                        stopped = True
                        deadline = loop.time() + DEFAULT_AUXILIARY_TIMEOUT_SECONDS
                    workflow = _owned(parent / "workflows" / workflow_id, context.home)
                    manifest_path = workflow / "state.json"
                    manifest_raw = None
                    def terminal_bytes() -> bytes:
                        nonlocal manifest_raw
                        manifest_raw = read(manifest_path)
                        return manifest_raw
                    manifest = native_outcome_manifest(notice, terminal_bytes) if manifest_path.exists() else None
                    if manifest is not None:
                        state = manifest.get("state", {})
                        origin = native_terminal_origin(manifest, notice, events(parent),
                            parent_session_id=invocation.session_id, workflow_id=workflow_id,
                            agent_budget=options["agent_budget"], client_prompt_ids=client_prompt_ids)
                        if origin is not None:
                            traces = await export_family(state)
                            if read(manifest_path) != manifest_raw:
                                raise ProviderError("NATIVE_WORKFLOW_CAPTURE_CHANGED", "native workflow state changed during terminal capture", ambiguous=True)
                            snapshot = NativeWorkflowSnapshot(parent_session_id=invocation.session_id, workflow_id=workflow_id,
                                notice=notice, manifest=manifest_raw, script=read(workflow / "script.rhai"),
                                args=read(workflow / "args.json"), journal=read(workflow / "journal.jsonl"),
                                report=read(workflow / "scratch/report.md") if (workflow / "scratch/report.md").exists() else b"",
                                traces=traces, shutdown={}, parent_completion_origin=origin)
                            # Preserve before session close can evict native state.
                            for name, raw in (("state.json", snapshot.manifest), ("script.rhai", snapshot.script),
                                              ("args.json", snapshot.args), ("journal.jsonl", snapshot.journal), ("report.md", snapshot.report)):
                                target = provider_dir / "native-captured" / name
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_bytes(raw)
                            record("native-captured/notice.json", dict(notice))
                            record("native-captured/parent-completion-origin.json", origin)
                            break
                if loop.time() >= deadline:
                    raise ProviderError("NATIVE_WORKFLOW_TIMEOUT", "native workflow exceeded its owned attempt watchdog", ambiguous=True)
                client.changed.clear()
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(client.changed.wait(), min(0.2, max(0.001, deadline - loop.time())))
            closed = await rpc(conn.close_session(session_id=invocation.session_id), cleanup=True)
            closed_value = closed.model_dump(mode="json", by_alias=True, exclude_none=True) if closed else {}
            close_outcome = closed_value.get("_meta", {}).get("x.ai/closeOutcome")
            record("native-session-close.json", closed_value)
        except BaseException:
            if workflow_id is None and client.latest is not None:
                workflow_id = client.latest["update"]["run_id"]
            if workflow_id is not None and not stopped:
                with suppress(Exception):
                    await prompt("/workflow stop " + workflow_id, cleanup=True)
            # Retain the latest owned state even when a complete snapshot cannot be proved.
            if workflow_id is not None:
                with suppress(Exception):
                    workflow = _owned(parent / "workflows" / workflow_id, context.home)
                    for name in ("state.json", "script.rhai", "args.json", "journal.jsonl", "scratch/report.md"):
                        source = workflow / name
                        if source.exists():
                            target = provider_dir / "native-incomplete" / name
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(read(source))
            raise
        finally:
            shutdown = await close_native_process(conn, process)
            record("native-process-shutdown.json", shutdown)
    if snapshot is None:
        raise ProviderError("NATIVE_WORKFLOW_CAPTURE_INVALID", "native workflow has no terminal snapshot")
    from dataclasses import replace

    return replace(snapshot, shutdown={**shutdown, "session_close_outcome": close_outcome})
