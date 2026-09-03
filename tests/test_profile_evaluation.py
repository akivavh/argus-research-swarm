"""The PROFILE qualification ladder is gone. These tests replace the old
blind-judge promotion checks with the criterion that the machinery no longer
exists.
"""

from __future__ import annotations

import importlib

import pytest

from research_swarm.live_campaign import STAGE_DEPENDENCIES, STAGE_KINDS, STAGE_ORDER
from research_swarm.live_execution import LiveExecutionError, create_live_stage_executor


def test_profile_evaluation_module_is_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("research_swarm.profile_evaluation")


def test_campaign_stage_order_has_no_profile() -> None:
    assert STAGE_ORDER == ("C0", "C1", "CAPACITY", "C2", "C3")
    assert "PROFILE" not in STAGE_KINDS
    assert "PROFILE" not in STAGE_DEPENDENCIES


def test_c3_depends_on_c2_only() -> None:
    assert STAGE_DEPENDENCIES["C3"] == ("C2",)


def test_create_live_stage_executor_rejects_profile() -> None:
    with pytest.raises(LiveExecutionError) as captured:
        create_live_stage_executor("PROFILE")
    assert captured.value.code == "LIVE_STAGE_UNSUPPORTED"


def test_remaining_live_stages_are_constructable() -> None:
    for stage_id in ("C0", "C1", "CAPACITY", "C2", "C3"):
        executor = create_live_stage_executor(stage_id)
        assert executor.stage_id == stage_id


def test_builtin_candidates_have_no_qualification_state() -> None:
    from research_swarm.builtin_profiles import builtin_specialist_candidates

    for candidate in builtin_specialist_candidates():
        assert "qualification_state" not in candidate
        assert candidate["provenance"]["origin"]


def test_adjudicate_qualification_is_not_a_public_profile_api() -> None:
    import research_swarm.profiles as profiles

    assert not hasattr(profiles.ProfileRegistry, "qualify")
    assert not hasattr(profiles.ProfileRegistry, "prefer")
    assert not hasattr(profiles.ProfileRegistry, "retire")
