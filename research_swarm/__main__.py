"""Allow ``python -m research_swarm`` as a wire-test entrypoint."""

from __future__ import annotations

from research_swarm.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
