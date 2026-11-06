"""Grok vendor notifications on the maintained ACP transport, not a scheduler."""

import asyncio
from collections.abc import Mapping
from copy import deepcopy
import re
import subprocess
from typing import Any

import acp

from .provider import ProviderError, _terminate_process_tree


class WorkflowACPClient(acp.Client):
    """Bind one parent session and workflow; retain callback errors for the host.

    The SDK logs notification-handler failures rather than returning them to an
    awaiting RPC. Keep an explicit error latch so an invalid notification cannot
    disappear while the provider continues toward a successful receipt.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.latest: dict[str, Any] | None = None
        self.catalog: dict[str, Any] | None = None
        self.changed = asyncio.Event()
        self.error: ProviderError | None = None

    def raise_if_invalid(self) -> None:
        if self.error is not None:
            raise self.error

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        if hasattr(update, "model_dump"):
            update = update.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(update, Mapping) and update.get("sessionUpdate") == "available_commands_update":
            if session_id == self.session_id:
                self.catalog = {"sessionId": session_id, "update": deepcopy(dict(update))}
        await self._workflow({"sessionId": session_id, "update": update})

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        if method == "x.ai/session_notification":
            await self._workflow(params)

    async def _workflow(self, params: Mapping[str, Any]) -> None:
        update = params.get("update")
        if not isinstance(update, Mapping) or update.get("sessionUpdate") != "workflow_updated":
            return
        previous = (self.latest or {}).get("update", {})
        revision = update.get("revision")
        valid = (
            params.get("sessionId") == self.session_id
            and isinstance(update.get("run_id"), str)
            and re.fullmatch(r"wf_[0-9a-f]{32}", update["run_id"]) is not None
            and type(revision) is int and revision >= 0
            and (not previous or (
                update["run_id"] == previous["run_id"]
                and revision >= previous["revision"]
                # Native live_elapsed_ms advances without a state revision.
                # Keep all received frames, but compare the revision's state
                # separately from that observational clock.
                and (revision != previous["revision"] or
                     {key: value for key, value in update.items() if key != "elapsed_ms"} ==
                     {key: value for key, value in previous.items() if key != "elapsed_ms"})
            ))
        )
        if not valid:
            self.error = self.error or ProviderError(
                "NATIVE_WORKFLOW_IDENTITY_INVALID", "native workflow notification identity/revision conflicts",
            )
        elif self.error is None:
            self.latest = deepcopy(dict(params))
        self.changed.set()

    async def _reject_request(self, *args: Any, **kwargs: Any) -> Any:
        self.error = self.error or ProviderError(
            "NATIVE_WORKFLOW_CLIENT_REQUEST", "native workflow requested an unadvertised client capability",
        )
        self.changed.set()
        raise acp.RequestError.method_not_found("unadvertised client capability")

    ext_method = _reject_request
    request_permission = _reject_request
    read_text_file = _reject_request
    write_text_file = _reject_request
    create_terminal = _reject_request
    terminal_output = _reject_request
    release_terminal = _reject_request
    wait_for_terminal_exit = _reject_request
    kill_terminal = _reject_request
    create_elicitation = _reject_request


class _AsyncProcessHandle:
    """Reuse the existing owned-tree terminator from its worker thread."""

    def __init__(self, process: asyncio.subprocess.Process, loop: asyncio.AbstractEventLoop) -> None:
        self.process, self.loop, self.pid = process, loop, process.pid

    def poll(self) -> int | None:
        return self.process.returncode

    def kill(self) -> None:
        self.loop.call_soon_threadsafe(self.process.kill)

    def wait(self, timeout: float | None = None) -> int:
        future = asyncio.run_coroutine_threadsafe(self.process.wait(), self.loop)
        try:
            return future.result(timeout)
        except TimeoutError as exc:
            future.cancel()
            raise subprocess.TimeoutExpired(str(self.pid), timeout) from exc


async def close_native_process(
    connection: Any, process: asyncio.subprocess.Process, *, grace_seconds: float = 10,
) -> dict[str, Any]:
    """Close both SDK and owned pipe, then drain or terminate that exact tree.

    SDK connect_to_agent does not own the subprocess; its MessageSender.close
    stops the send queue. The caller still owns stdin EOF and process cleanup,
    as in the SDK's own spawn_stdio_transport context manager.
    """
    result: dict[str, Any] = {"stdin_closed": False, "forced_termination": False}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + grace_seconds

    async def bounded(awaitable: Any) -> Any:
        return await asyncio.wait_for(awaitable, max(0.001, deadline - loop.time()))

    try:
        await bounded(connection.close())
    except Exception as exc:
        result["sdk_close_error"] = type(exc).__name__
    if process.stdin is not None:
        process.stdin.close()
        result["stdin_closed"] = True
        try:
            await bounded(process.stdin.wait_closed())
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            result["stdin_close_error"] = type(exc).__name__
    try:
        await bounded(process.wait())
    except asyncio.TimeoutError:
        result["forced_termination"] = True
        result["termination_reason"] = await asyncio.to_thread(
            _terminate_process_tree, _AsyncProcessHandle(process, loop),
        )
        try:
            await asyncio.wait_for(process.wait(), 10)
        except asyncio.TimeoutError as exc:
            raise ProviderError("NATIVE_WORKFLOW_ORPHAN_UNVERIFIED", "owned native workflow process did not terminate",
                                ambiguous=True, details={"pid": process.pid, **result}) from exc
    result["exit_code"] = process.returncode
    return result
