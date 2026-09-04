"""Identity of the engine that will execute a run.

A checkout fills git fields only when this tree *is* the git toplevel. An
installed wheel, ``uv tool install``, or a copy sitting inside someone else's
repo must not inherit that repo's HEAD. Capture at run creation; the supervisor
recaptures at start and refuses ``ENGINE_IDENTITY_MISMATCH`` when the two
differ. A missing stamp is adopted as the live identity, not a mismatch.
A later checkout must not rewrite what the receipt says ran.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import __version__
from .archive import RunArchive
from .verification import runtime_fingerprint

ENGINE_IDENTITY_RELATIVE = "runtime/engine-identity.v1.json"
ENGINE_IDENTITY_MISMATCH_RELATIVE = "runtime/engine-identity-mismatch.v1.json"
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
    fingerprint = runtime_fingerprint()
    identity: dict[str, Any] = {
        "schema_version": ENGINE_IDENTITY_SCHEMA,
        "distribution_tree_sha256": fingerprint.tree_sha256,
        "package_version": __version__,
        "source": "installed",
        "commit": None,
        "branch": None,
        "dirty": None,
    }
    try:
        toplevel = _git(runner, source_root, "rev-parse", "--show-toplevel")
    except _GitUnavailable:
        return identity
    if not _toplevel_is_engine_checkout(source_root, toplevel):
        return identity
    try:
        identity["source"] = "checkout"
        identity["commit"] = _git(runner, source_root, "rev-parse", "HEAD") or None
        identity["branch"] = (
            _git(runner, source_root, "rev-parse", "--abbrev-ref", "HEAD") or None
        )
        porcelain = _git(
            runner, source_root, "status", "--porcelain", "--untracked-files=all"
        )
        identity["dirty"] = bool(porcelain)
    except _GitUnavailable:
        identity["source"] = "installed"
        identity["commit"] = None
        identity["branch"] = None
        identity["dirty"] = None
    return identity


def _toplevel_is_engine_checkout(source_root: Path, toplevel: str) -> bool:
    if not toplevel:
        return False
    try:
        return Path(toplevel).resolve() == source_root.resolve()
    except OSError:
        return False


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
        "distribution_tree_sha256": payload.get("distribution_tree_sha256"),
        "package_version": payload.get("package_version"),
        "source": payload.get("source"),
        "commit": payload.get("commit"),
        "branch": payload.get("branch"),
        "dirty": payload.get("dirty"),
    }


def identities_match(
    expected: Mapping[str, Any] | None,
    actual: Mapping[str, Any] | None,
) -> bool:
    """True only when both snapshots name the same engine on the receipt fields."""

    if not isinstance(expected, Mapping) or not isinstance(actual, Mapping):
        return False
    return receipt_engine(expected) == receipt_engine(actual)


def write_engine_identity_mismatch(
    archive: RunArchive, payload: Mapping[str, Any]
) -> None:
    archive.write_atomic(ENGINE_IDENTITY_MISMATCH_RELATIVE, dict(payload))


def load_engine_identity_mismatch(archive: RunArchive) -> dict[str, Any] | None:
    try:
        payload = archive.read_json(ENGINE_IDENTITY_MISMATCH_RELATIVE)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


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
