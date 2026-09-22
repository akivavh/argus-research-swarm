"""The installed contract must not resolve to a top-level ``scripts`` package.

An editable install used to force-include ``scripts/shared_research_contract.py``
into ``site-packages`` while the ``.pth`` appended the checkout at the end of
``sys.path``. ``import scripts`` then bound a stale copy that lacked
``schema_path_for_version``, and every global CLI command crashed. The contract
module ships inside ``research_swarm`` so both ``uv tool install`` and an
editable install load the same module the package itself imported. Refs #168.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

from research_swarm.verification import runtime_fingerprint


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_wheel_does_not_ship_a_top_level_scripts_package() -> None:
    document = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force_include = document["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    shipped = {str(destination) for destination in force_include.values()}
    assert not any(
        item == "scripts" or item.startswith("scripts/") for item in shipped
    ), shipped
    assert "catalogs/team-presets" in shipped


def test_frozen_contract_ignores_a_stale_scripts_package(tmp_path: Path) -> None:
    stale_root = tmp_path / "site-packages"
    stale_scripts = stale_root / "scripts"
    stale_scripts.mkdir(parents=True)
    (stale_scripts / "__init__.py").write_text("", encoding="utf-8")
    (stale_scripts / "shared_research_contract.py").write_text(
        "CONTRACT_VERSION = 'stale'\n",
        encoding="utf-8",
    )
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "stale, repo = sys.argv[1], sys.argv[2]\n"
        "sys.path.insert(0, repo)\n"
        "sys.path.insert(0, stale)\n"
        "import research_swarm.contracts.shared_v1 as facade\n"
        "resolved = Path(facade._frozen.__file__).resolve()\n"
        "assert resolved == Path(repo) / 'research_swarm' / 'shared_research_contract.py', resolved\n"
        "assert hasattr(facade._frozen, 'schema_path_for_version')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(stale_root), str(REPO_ROOT)],
        cwd=tmp_path,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_runtime_fingerprint_allows_a_wheel_without_top_level_scripts(tmp_path: Path) -> None:
    package = tmp_path / "research_swarm"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "shared_research_contract.py").write_text("x = 1\n", encoding="utf-8")
    schemas = tmp_path / "schemas"
    schemas.mkdir()
    (schemas / "__init__.py").write_text("", encoding="utf-8")
    (schemas / "example.schema.json").write_text("{}\n", encoding="utf-8")

    fingerprint = runtime_fingerprint(package)

    assert fingerprint.file_count == 4
