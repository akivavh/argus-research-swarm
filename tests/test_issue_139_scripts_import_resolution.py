"""The test session must import ``scripts`` from the checkout, not from site-packages.

``uv sync --locked --extra test`` installs ``research_swarm`` in editable mode --
a ``.pth`` file whose single line appends the checkout to the *end* of
``sys.path``, after ``site-packages``. Older wheels force-included a partial
``scripts`` package there. Because ``site-packages`` precedes the ``.pth``
entry, a bare ``pytest`` resolved ``scripts`` to that copy and every
``scripts.<helper>`` import raised ``ModuleNotFoundError``; ``python -m pytest``
happened to pass only because it prepends the working directory.
``pythonpath = ["."]`` in ``pyproject.toml`` puts the checkout first for both
invocations. The frozen contract itself now lives in ``research_swarm`` and is
not part of that package. Refs #139, #168.
"""

from __future__ import annotations

import importlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Helpers the wheel deliberately does not ship; they must come from the checkout.
UNPACKAGED_HELPERS = ("scripts.repo_root", "scripts.replay_sealed_run")


def test_scripts_package_resolves_to_the_checkout() -> None:
    scripts = importlib.import_module("scripts")
    resolved = Path(scripts.__file__).resolve()
    assert resolved == REPO_ROOT / "scripts" / "__init__.py", (
        f"scripts resolved to {resolved}; expected the checkout copy under {REPO_ROOT}"
    )


def test_unpackaged_script_helpers_import_from_the_checkout() -> None:
    for name in UNPACKAGED_HELPERS:
        module = importlib.import_module(name)
        resolved = Path(module.__file__).resolve()
        assert resolved.parent == REPO_ROOT / "scripts", (
            f"{name} resolved to {resolved}; expected the checkout copy"
        )
