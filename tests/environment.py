"""Optional dependencies that live outside this repository."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SWARM_ROOT = Path(os.environ.get("RESEARCH_SWARM_LEGACY_REFERENCE", ""))

legacy_swarm_required = pytest.mark.skipif(
    not LEGACY_SWARM_ROOT.is_dir(),
    reason="legacy reference tree is not present",
)

grok_cli_required = pytest.mark.skipif(
    shutil.which("grok") is None,
    reason="the grok CLI is not installed on this machine",
)


def path_required(path: Path, label: str) -> pytest.MarkDecorator:
    return pytest.mark.skipif(
        not path.exists(), reason=f"{label} is not present: {path}"
    )


def require_legacy_swarm() -> None:
    if not LEGACY_SWARM_ROOT.is_dir():
        pytest.skip(
            "legacy reference tree is not present",
            allow_module_level=True,
        )
