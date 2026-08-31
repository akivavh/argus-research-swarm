"""Git identity of the engine that will execute a run.

The package is installed editable against the working tree, so the checked-out
branch is the engine. Capture at run start; a later checkout must not rewrite
what the receipt says ran.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .archive import RunArchive

ENGINE_IDENTITY_RELATIVE = "runtime/engine-identity.v1.json"
ENGINE_IDENTITY_SCHEMA = "engine-identity.v1"
_GIT_TIMEOUT_SECONDS = 5


def package_source_root() -> Path:
    return Path(__file__).resolve().parent.parent


def capture_engine_identity(
    *,
    root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    source_root = Path(root) if root is not None else package_source_root()
    identity: dict[str, Any] = {
        "schema_version": ENGINE_IDENTITY_SCHEMA,
        "commit": None,
        "branch": None,
        "dirty": None,
    }
    try:
        identity["commit"] = _git(runner, source_root, "rev-parse", "HEAD") or None
        identity["branch"] = (
            _git(runner, source_root, "rev-parse", "--abbrev-ref", "HEAD") or None
        )
        porcelain = _git(
            runner, source_root, "status", "--porcelain", "--untracked-files=all"
        )
        identity["dirty"] = bool(porcelain)
    except _GitUnavailable:
        return identity
    return identity


def write_engine_identity(archive: RunArchive, identity: Mapping[str, Any]) -> None:
    archive.write_atomic(ENGINE_IDENTITY_RELATIVE, dict(identity))


def load_engine_identity(archive: RunArchive) -> dict[str, Any] | None:
    try:
        payload = archive.read_json(ENGINE_IDENTITY_RELATIVE)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def receipt_engine(identity: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = identity or {}
    return {
        "commit": payload.get("commit"),
        "branch": payload.get("branch"),
        "dirty": payload.get("dirty"),
    }


class _GitUnavailable(Exception):
    pass


def _git(
    runner: Callable[..., subprocess.CompletedProcess[str]],
    root: Path,
    *args: str,
) -> str:
    try:
        completed = runner(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, subprocess.SubprocessError) as exc:
        raise _GitUnavailable(str(exc)) from exc
    if completed.returncode != 0:
        raise _GitUnavailable(
            (completed.stderr or completed.stdout or f"git exit {completed.returncode}").strip()
        )
    return (completed.stdout or "").strip()
