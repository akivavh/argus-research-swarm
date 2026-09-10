"""Issue #123 (1): the unreachable PROFILE execution plumbing is gone.

``create_live_stage_executor`` refuses ``PROFILE`` and ``LiveStageExecutor``
dispatches only ``C0``/``C1``/``CAPACITY``/``C2``/``C3``, so the frozen-corpus
qualification subsystem reached only through ``_profiles`` could never run.
These tests pin the dispatcher rejection and the absence of the machinery it
made unreachable.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from research_swarm import live_execution
from research_swarm.live_campaign import LiveStageContext
from research_swarm.live_execution import (
    LiveExecutionError,
    LiveStageExecutor,
    create_live_stage_executor,
)


REMOVED_SYMBOLS = (
    "FrozenCorpusAcquirer",
    "FrozenCorpusAnalyzer",
    "FrozenCorpusProfileQualificationDriver",
    "OfflineProfileJudge",
    "PairedProfileQualificationDriver",
    "ProfileQualificationDriver",
    "ProviderFrozenCorpusAnalyzer",
    "QualificationArmRunner",
    "QualificationResearchArmRunner",
    "ResearchFrozenCorpusAcquirer",
    "UnconfiguredProfileQualificationDriver",
    "adjudicate_qualification",
    "build_blind_package",
    "promotion_receipt_content_sha256",
)


def _profile_stage_context(tmp_path: Path) -> LiveStageContext:
    return LiveStageContext(
        root=tmp_path,
        campaign={"campaign_id": "campaign-offline"},
        authorization={"authorization_id": "authorization-offline"},
        stage={"stage_id": "PROFILE"},
        attempt_token={"attempt_id": "attempt-offline"},
        attempt_token_path=tmp_path / "attempt-token.json",
    )


def test_removed_profile_execution_symbols_are_absent() -> None:
    present = [name for name in REMOVED_SYMBOLS if hasattr(live_execution, name)]
    assert present == []
    assert set(live_execution.__all__).isdisjoint(REMOVED_SYMBOLS)


def test_stage_executor_carries_no_profile_qualification_driver() -> None:
    assert not hasattr(LiveStageExecutor, "_profiles")
    assert "profiles" not in LiveStageExecutor.__dataclass_fields__
    parameters = inspect.signature(create_live_stage_executor).parameters
    assert "profile_driver" not in parameters


def test_dispatcher_rejects_profile_without_any_profile_driver(tmp_path: Path) -> None:
    executor = LiveStageExecutor(
        stage_id="PROFILE", research=object(), capacity=object()
    )
    with pytest.raises(LiveExecutionError) as captured:
        executor(_profile_stage_context(tmp_path))
    assert captured.value.code == "LIVE_STAGE_UNSUPPORTED"
    assert captured.value.message == "PROFILE"


def test_supported_stages_still_dispatch_after_the_removal(tmp_path: Path) -> None:
    for stage_id in ("C0", "C1", "CAPACITY", "C2", "C3"):
        executor = create_live_stage_executor(stage_id)
        assert executor.stage_id == stage_id
        context = _profile_stage_context(tmp_path)
        with pytest.raises(LiveExecutionError) as captured:
            executor(context)
        assert captured.value.code == "LIVE_STAGE_ID_MISMATCH"
