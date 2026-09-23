#!/usr/bin/env python3
"""Validate server.json against the pinned MCP registry schema.

The schema is the 2025-12-11 server schema from
https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft7Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SERVER_PATH = ROOT / "server.json"
SCHEMA_PATH = ROOT / "scripts" / "data" / "mcp-registry-server.schema.json"


def validate_server_json(
    server_path: Path | None = None,
    schema_path: Path | None = None,
) -> list[str]:
    server = Path(server_path) if server_path is not None else SERVER_PATH
    schema = Path(schema_path) if schema_path is not None else SCHEMA_PATH
    document = json.loads(server.read_text(encoding="utf-8"))
    spec = json.loads(schema.read_text(encoding="utf-8"))
    validator = Draft7Validator(spec, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(document), key=lambda item: list(item.absolute_path))
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in errors
    ]


def main() -> int:
    errors = validate_server_json()
    if errors:
        for line in errors:
            print(line, file=sys.stderr)
        return 1
    print("server.json: valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
