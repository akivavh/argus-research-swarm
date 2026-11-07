"""Exercise Grok's vendor messages through the maintained ACP SDK."""

import asyncio
from copy import deepcopy
import os
import subprocess
import sys

import acp
from acp._transport import memory_transport_pair
import pytest

from research_swarm.native_workflow_transport import WorkflowACPClient, close_native_process
from research_swarm.provider import ProviderError


SID = "00000000-0000-4000-8000-000000000173"
WID = "wf_" + "a" * 32


def notice(revision=1, status="active"):
    return {"sessionId": SID, "update": {
        "sessionUpdate": "workflow_updated", "run_id": WID,
        "revision": revision, "status": status,
    }}


def test_sdk_preserves_native_session_binding_and_vendor_notifications():
    async def exercise():
        left, right = memory_transport_pair()
        client = WorkflowACPClient(SID)
        conn = acp.connect_to_agent(client, left)
        try:
            pending = asyncio.create_task(conn.new_session(
                cwd="/owned", sessionId=SID, modelId="grok-4.6",
                startupHints={"nonInteractive": True},
            ))
            request = await asyncio.wait_for(right.receive(), 1)
            assert request["method"] == "session/new"
            assert request["params"]["_meta"]["sessionId"] == SID
            await right.send({"jsonrpc": "2.0", "id": request["id"],
                              "result": {"sessionId": SID}})
            assert (await pending).session_id == SID
            # A prompt's return does not create or complete a workflow.
            assert client.latest is None
            await right.send({"jsonrpc": "2.0", "method": "_x.ai/session_notification",
                              "params": notice()})
            await asyncio.wait_for(client.changed.wait(), 1)
            assert client.latest == notice()
            client.raise_if_invalid()
            client.changed.clear()
            await right.send({"jsonrpc": "2.0", "method": "_x.ai/session_notification",
                              "params": notice(2, "complete")})
            await asyncio.wait_for(client.changed.wait(), 1)
            assert client.latest["update"]["status"] == "complete"
            client.raise_if_invalid()
        finally:
            await conn.close()
            await right.close()
    asyncio.run(exercise())


@pytest.mark.parametrize("mutation", ["owner", "workflow", "revision", "conflict"])
def test_invalid_native_notification_remains_visible_to_the_provider(mutation):
    async def exercise():
        client = WorkflowACPClient(SID)
        await client.ext_notification("x.ai/session_notification", notice(2))
        bad = deepcopy(notice(3))
        if mutation == "owner":
            bad["sessionId"] = "00000000-0000-4000-8000-000000000999"
        elif mutation == "workflow":
            bad["update"]["run_id"] = "wf_" + "b" * 32
        elif mutation == "revision":
            bad["update"]["revision"] = 1
        else:
            bad["update"]["revision"] = 2
            bad["update"]["status"] = "complete"
        await client.ext_notification("x.ai/session_notification", bad)
        with pytest.raises(ProviderError, match="native workflow"):
            client.raise_if_invalid()
    asyncio.run(exercise())


def test_owned_stdio_pipe_is_closed_after_the_sdk_connection():
    async def exercise():
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'READY\\n'); sys.stdout.buffer.flush(); sys.stdin.buffer.read()",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, **options,
        )
        class Connection:
            closed = False
            async def close(self):
                self.closed = True  # Like the SDK, this stops its pump, not the owned pipe.
        connection = Connection()
        try:
            assert await asyncio.wait_for(process.stdout.readline(), 5) == b"READY\n"
            result = await close_native_process(connection, process, grace_seconds=5)
            assert connection.closed
            assert result["stdin_closed"] is True
            assert result["forced_termination"] is False
            assert result["exit_code"] == 0
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    asyncio.run(exercise())


def test_same_native_revision_can_report_a_later_elapsed_clock_without_state_change():
    async def exercise():
        client = WorkflowACPClient(SID)
        first = notice(4)
        first["update"]["elapsed_ms"] = 51
        second = deepcopy(first)
        second["update"]["elapsed_ms"] = 52
        await client.ext_notification("x.ai/session_notification", first)
        await client.ext_notification("x.ai/session_notification", second)
        client.raise_if_invalid()
        assert client.latest == second
        conflict = deepcopy(second)
        conflict["update"]["agents_used"] = 2
        await client.ext_notification("x.ai/session_notification", conflict)
        with pytest.raises(ProviderError):
            client.raise_if_invalid()
    asyncio.run(exercise())
