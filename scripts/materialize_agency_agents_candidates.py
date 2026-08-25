#!/usr/bin/env python3
"""Materialize pinned agency-agents methods as CANDIDATE source bundles."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_swarm.agency_agents_catalog import (  # noqa: E402
    default_agency_catalog_root,
    materialize_agency_agents_candidate_catalog,
)


def main() -> int:
    catalog_root = default_agency_catalog_root(ROOT)
    built = materialize_agency_agents_candidate_catalog(catalog_root)
    print(
        json.dumps(
            {
                "ok": True,
                "catalog_root": built["catalog_root"],
                "profile_count": built["manifest"]["profile_count"],
                "profile_ids": built["manifest"]["profile_ids"],
                "profile_content_sha256_list": built["manifest"][
                    "profile_content_sha256_list"
                ],
                "source_bundle_tree_sha256_list": built["manifest"][
                    "source_bundle_tree_sha256_list"
                ],
                "upstream_commit": built["manifest"]["upstream_commit"],
                "import_state": "CANDIDATE",
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
