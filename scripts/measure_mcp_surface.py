#!/usr/bin/env python3
"""Measure the MCP stdio surface: initialize instructions and tools/list.

Speaks initialize, then tools/list, over stdio. Bytes are UTF-8. The tools/list
payload is the JSON array of tool objects the client receives (name, description,
input schema, output schema, annotations). total_bytes adds the server
instructions. approx_tokens is total_bytes // 4.

    python scripts/measure_mcp_surface.py
    python scripts/measure_mcp_surface.py --advanced
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]


def _dump_bytes(value: Any) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
    )


async def _measure_once(*, advanced: bool, python: str) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    args = ["-m", "research_swarm", "mcp"]
    if advanced:
        args.append("--advanced")
    env = {
        "PYTHONPATH": str(REPO),
        "PYTHONIOENCODING": "utf-8",
        "NO_COLOR": "1",
    }
    params = StdioServerParameters(
        command=python,
        args=args,
        env=env,
        cwd=str(REPO),
    )
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errors:
        try:
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await asyncio.wait_for(session.initialize(), timeout=30)
                    instructions = (
                        getattr(initialized, "instructions", None) or session.instructions or ""
                    )
                    listed = await asyncio.wait_for(session.list_tools(), timeout=30)
        except Exception as exc:
            errors.seek(0)
            captured = errors.read().strip()
            detail = f"{type(exc).__name__}: {exc}"
            if captured:
                detail = f"{detail}\n{captured}"
            raise RuntimeError(detail) from exc
    dumped: list[dict[str, Any]] = []
    descriptions = 0
    input_schemas = 0
    output_schemas = 0
    names: list[str] = []
    for tool in listed.tools:
        item = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        dumped.append(item)
        names.append(str(tool.name))
        descriptions += len(str(item.get("description") or "").encode("utf-8"))
        input_schemas += _dump_bytes(item.get("inputSchema") or {})
        output_schemas += _dump_bytes(item.get("outputSchema") or {})
    tools_list_bytes = len(
        json.dumps(dumped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    instructions_bytes = len(str(instructions).encode("utf-8"))
    total = tools_list_bytes + instructions_bytes
    return {
        "advanced": advanced,
        "approx_tokens": total // 4,
        "descriptions_bytes": descriptions,
        "descriptions_plus_input_schemas_bytes": descriptions + input_schemas,
        "input_schemas_bytes": input_schemas,
        "instructions_bytes": instructions_bytes,
        "instructions_chars": len(str(instructions)),
        "output_schemas_bytes": output_schemas,
        "tool_count": len(names),
        "tool_names": sorted(names),
        "tools_list_bytes": tools_list_bytes,
        "total_bytes": total,
    }


def measure(*, advanced: bool = False, python: str | None = None) -> dict[str, Any]:
    """Return the stdio measurement for the default server or ``--advanced``."""

    return asyncio.run(
        _measure_once(advanced=advanced, python=python or sys.executable)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--advanced",
        action="store_true",
        help="measure research-swarm mcp --advanced",
    )
    args = parser.parse_args(argv)
    payload = measure(advanced=args.advanced)
    json.dump(payload, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
