from __future__ import annotations

import hashlib

import pytest

from research_swarm.archive import canonical_json
from research_swarm.builtin_profiles import (
    builtin_qualification_pack,
    builtin_specialist_candidates,
)
from research_swarm.models import validate_specialist_profile_snapshot


def test_builtin_profiles_are_valid_distinct_candidates_with_held_out_packs() -> None:
    candidates = builtin_specialist_candidates()
    assert len(candidates) == 2
    assert {item["capability"] for item in candidates} == {
        "SCIENTIFIC_METHOD",
        "QUANTITATIVE_ANALYSIS",
    }
    assert len({item["content_sha256"] for item in candidates}) == 2

    for candidate in candidates:
        assert validate_specialist_profile_snapshot(candidate) == candidate
        assert candidate["qualification_state"] == "CANDIDATE"
        assert candidate["qualification"]["run_ids"] == []
        pack = builtin_qualification_pack(candidate["profile_id"])
        assert pack["schema_version"] == "specialist-profile-benchmark-pack.v1"
        assert len(pack["workloads"]) == 3
        assert len({item["workload_id"] for item in pack["workloads"]}) == 3
        assert {item["capability"] for item in pack["workloads"]} == {
            candidate["capability"]
        }
        assert hashlib.sha256(canonical_json(pack)).hexdigest()


def test_builtin_values_are_defensive_copies_and_unknown_pack_fails() -> None:
    first = builtin_specialist_candidates()
    first[0]["method_checklist"].append("mutation")
    second = builtin_specialist_candidates()
    assert "mutation" not in second[0]["method_checklist"]

    pack = builtin_qualification_pack(second[0]["profile_id"])
    pack["workloads"].clear()
    assert len(builtin_qualification_pack(second[0]["profile_id"])["workloads"]) == 3
    with pytest.raises(KeyError, match="no built-in qualification pack"):
        builtin_qualification_pack("missing")
