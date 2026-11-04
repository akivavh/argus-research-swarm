"""Explicit, hashed operator configuration for an isolated Grok candidate.

Nothing in a request, roster or model output selects a runtime. The two trusted
environment references travel together across the detached-worker boundary.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from .grok_isolation import (
    GrokBinaryPin, GrokIsolationError, _is_reparse_or_symlink, _require_regular,
)

CANDIDATE_PATH_ENV = "RESEARCH_SWARM_GROK_CANDIDATE_MANIFEST"
CANDIDATE_SHA_ENV = "RESEARCH_SWARM_GROK_CANDIDATE_SHA256"
CONFIGURATION_RELATIVE_PATH = "provider-configuration.v1.json"
_MANIFEST_MAX_BYTES = 64 * 1024


def _invalid(*, drift: bool = False) -> GrokIsolationError:
    return GrokIsolationError(
        "BLOCKED_PROVIDER_CANDIDATE_DRIFT" if drift else "BLOCKED_PROVIDER_CANDIDATE",
        "Pinned operator Grok candidate configuration changed" if drift
        else "Grok candidate requires a valid, hashed, regular local operator manifest",
    )


def _regular_local(path: Path) -> Path:
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        raise _invalid()
    try:
        for component in (path, *path.parents):
            if _is_reparse_or_symlink(component):
                raise _invalid()
        _require_regular(path, "Grok candidate file")
        return path.resolve(strict=True)
    except (OSError, GrokIsolationError) as exc:
        raise _invalid() from exc


def _unique_json(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise _invalid()
        value[key] = item
    return value


@dataclass(frozen=True)
class GrokCandidate:
    manifest_path: Path
    manifest_sha256: str
    executable: Path
    binary_pin: GrokBinaryPin
    require_mcp_ready: bool = True

    def child_environment(self) -> dict[str, str]:
        return {CANDIDATE_PATH_ENV: str(self.manifest_path), CANDIDATE_SHA_ENV: self.manifest_sha256}

    def snapshot(self) -> dict:
        return {
            "schema_version": "grok-candidate-binding.v1",
            "manifest_path": str(self.manifest_path), "manifest_sha256": self.manifest_sha256,
            "executable": str(self.executable), "binary_pin": asdict(self.binary_pin),
            "require_mcp_ready": True,
        }

    def assert_unchanged(self) -> None:
        if load_grok_candidate(self.child_environment()) != self:
            raise _invalid(drift=True)


def load_grok_candidate(environment: Mapping[str, str]) -> GrokCandidate | None:
    path_value, hash_value = environment.get(CANDIDATE_PATH_ENV), environment.get(CANDIDATE_SHA_ENV)
    if path_value is None and hash_value is None:
        return None
    if (not isinstance(path_value, str) or not path_value
        or not isinstance(hash_value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", hash_value)):
        raise _invalid()
    manifest = _regular_local(Path(path_value))
    try:
        if manifest.stat().st_size > _MANIFEST_MAX_BYTES:
            raise _invalid()
        raw = manifest.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != hash_value.lower():
            raise _invalid(drift=True)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
        if (not isinstance(value, dict) or set(value) != {
            "schema_version", "executable", "binary_pin", "require_mcp_ready",
        } or value["schema_version"] != "grok-candidate.v1"
            or value["require_mcp_ready"] is not True or not isinstance(value["executable"], str)):
            raise _invalid()
        pin = value["binary_pin"]
        if (not isinstance(pin, dict) or set(pin) != {"version", "build", "channel", "sha256"}
            or not all(isinstance(part, str) for part in pin.values())):
            raise _invalid()
        binary_pin = GrokBinaryPin(**pin)
        executable = _regular_local(Path(value["executable"]))
        with executable.open("rb") as stream:
            observed_binary = hashlib.file_digest(stream, "sha256").hexdigest()
        if observed_binary != binary_pin.sha256:
            raise _invalid(drift=True)
        # Recheck path type after the reads; no reparse file is accepted by
        # following its target and subsequently hashing that target instead.
        _regular_local(Path(path_value))
        _regular_local(Path(value["executable"]))
        return GrokCandidate(manifest, digest, executable, binary_pin)
    except GrokIsolationError:
        raise
    except (OSError, ValueError, TypeError, AttributeError):
        raise _invalid() from None
