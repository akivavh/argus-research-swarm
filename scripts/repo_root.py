"""Checkout the hook scripts should measure.

Grok invokes `.grok/hooks/workflow.json` commands through
`$GROK_WORKSPACE_ROOT`, so each checkout or worktree runs its own copy of
the scripts. The hook payload also carries a cwd. Use it only when it looks
like this project (`pyproject.toml` and `research_swarm/`); otherwise fall
back to the script's own parent directory.
"""
from __future__ import annotations

from pathlib import Path


def script_fallback(script_file: str | Path | None = None) -> Path:
    here = Path(script_file) if script_file else Path(__file__)
    return here.resolve().parent.parent


def looks_like_checkout(path: Path) -> bool:
    return (path / "pyproject.toml").is_file() and (path / "research_swarm").is_dir()


def derive_repo_root(
    cwd: str | Path | None = None,
    *,
    script_file: str | Path | None = None,
) -> Path:
    fallback = script_fallback(script_file)
    if cwd in (None, ""):
        return fallback
    root = Path(cwd)
    if looks_like_checkout(root):
        return root.resolve()
    return fallback
