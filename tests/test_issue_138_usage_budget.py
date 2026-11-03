"""Issue #138: sealed usage_budget, estimate, preflight, runtime cutoff."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.cli import main
from research_swarm.controller import ResearchController
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import ProviderInvocation, ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.service import ResearchService, ServiceError
from research_swarm.usage_budget import (
    DEFAULT_USAGE_CEILING_TOKENS,
    EXPLICIT_128_MIN_TOKENS,
    REQUEST_SCHEMA_V1,
    REQUEST_SCHEMA_V1_1,
    REQUEST_SCHEMA_V1_3,
    USAGE_BUDGET_EXCEEDED,
    estimate_usage,
    recommended_width,
    reject_width_without_explicit_ceiling,
)
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_dynamic_controller import profile_sink, request as dyn_request
from tests.test_issue_101_branch_budget import _lens_with_proposals, _script_lens_then_siblings
from tests.test_specialist_profiles import profile as candidate_profile
from research_swarm.roster import build_roster
from tests.test_client_selected_controller import _member_from_snapshot


def _base_request(**overrides: Any) -> dict[str, Any]:
    value = {
        "question": "What does the primary documentation establish?",
        "deliverable": "A cited report with explicit gaps.",
    }
    value.update(overrides)
    return value


def test_usage_budget_default_roundtrip_keeps_default_source() -> None:
    first = validate_research_request(_base_request())
    payload = first.to_dict()
    assert payload["usage_budget"]["ceiling_source"] == "default"
    second = validate_research_request(payload)
    assert second.usage_budget["ceiling_source"] == "default"
    assert second.usage_budget["max_total_tokens"] == DEFAULT_USAGE_CEILING_TOKENS


def test_usage_budget_explicit_roundtrip_keeps_explicit_source() -> None:
    first = validate_research_request(
        _base_request(usage_budget={"max_total_tokens": 80_000_000})
    )
    second = validate_research_request(first.to_dict())
    assert second.usage_budget["ceiling_source"] == "explicit"
    assert second.usage_budget["max_total_tokens"] == 80_000_000


def test_usage_budget_omitted_materializes_50m_and_seals_v1_1() -> None:
    sealed = validate_research_request(_base_request())
    assert sealed.schema_version == REQUEST_SCHEMA_V1_3
    assert sealed.usage_budget == {
        "max_total_tokens": DEFAULT_USAGE_CEILING_TOKENS,
        "acknowledge_over_estimate": False,
        "ceiling_source": "default",
    }
    payload = sealed.to_dict()
    assert payload["schema_version"] == REQUEST_SCHEMA_V1_3
    assert payload["usage_budget"]["max_total_tokens"] == DEFAULT_USAGE_CEILING_TOKENS
    assert payload["usage_budget"]["ceiling_source"] == "default"


def test_legacy_v1_input_is_accepted_and_upgraded() -> None:
    sealed = validate_research_request(
        _base_request(schema_version=REQUEST_SCHEMA_V1)
    )
    assert sealed.schema_version == REQUEST_SCHEMA_V1_3


def test_usage_budget_rejects_non_int() -> None:
    with pytest.raises(IntakeError, match="positive integer"):
        validate_research_request(
            _base_request(usage_budget={"max_total_tokens": 1.5})
        )


def test_explicit_ceiling_above_default_is_recorded() -> None:
    sealed = validate_research_request(
        _base_request(
            schema_version=REQUEST_SCHEMA_V1_1,
            usage_budget={"max_total_tokens": 80_000_000},
        )
    )
    assert sealed.usage_budget["max_total_tokens"] == 80_000_000
    assert sealed.usage_budget["ceiling_source"] == "explicit"
    assert sealed.usage_budget["acknowledge_over_estimate"] is False


def test_128_members_without_explicit_budget_rejected() -> None:
    defaulted = validate_research_request(_base_request()).usage_budget
    with pytest.raises(IntakeError) as raised:
        reject_width_without_explicit_ceiling(128, defaulted)
    assert raised.value.code == USAGE_BUDGET_EXCEEDED
    assert "200000000" in str(raised.value) or "200_000_000" in str(raised.value)


def test_128_members_with_200m_accepted() -> None:
    sealed = validate_research_request(
        _base_request(usage_budget={"max_total_tokens": EXPLICIT_128_MIN_TOKENS})
    )
    reject_width_without_explicit_ceiling(128, sealed.usage_budget)


def test_recommended_width_follows_sizing_rule() -> None:
    assert recommended_width(5_000_000) == 4
    assert recommended_width(20_000_000) == 16
    assert recommended_width(DEFAULT_USAGE_CEILING_TOKENS) == 32
    assert recommended_width(EXPLICIT_128_MIN_TOKENS) == 128


def test_unknown_request_field_still_fails() -> None:
    with pytest.raises(IntakeError, match="unsupported fields"):
        validate_research_request(_base_request(not_a_field=1))


def test_estimate_uses_real_width_as_per_lens_denominator() -> None:
    request = validate_research_request(_base_request(mode="SINGLE")).to_dict()
    single = estimate_usage(
        request=request,
        roster={"members": [{}]},
        samples=[{"mode": "SINGLE", "width": 1, "total_tokens": 100, "sealed": True}],
    )
    assert single["per_lens"]["median"] == 100
    assert single["history"] == "sealed"
    panel = estimate_usage(
        request=validate_research_request(_base_request(mode="PANEL")).to_dict(),
        roster={"members": [{}, {}]},
        samples=[{"mode": "PANEL", "width": 2, "total_tokens": 200, "sealed": True}],
    )
    assert panel["per_lens"]["median"] == 100
    nearby = estimate_usage(
        request=validate_research_request(_base_request(mode="PANEL")).to_dict(),
        roster={"members": [{}] * 8},
        samples=[{"mode": "PANEL", "width": 16, "total_tokens": 1600, "sealed": True}],
    )
    assert nearby["history"] == "sealed"
    assert nearby["nearest_width"] == 16
    assert nearby["per_lens"]["median"] == 100


def test_estimate_uses_sealed_samples_not_raw() -> None:
    roster = {"members": [{"member_id": f"m{i}"} for i in range(8)]}
    request = validate_research_request(_base_request(mode="PANEL", search_plan={"default": "web_first"})).to_dict()
    raw = [{"mode": "PANEL", "width": 8, "total_tokens": 999_999_999, "sealed": False}]
    sealed = [
        {"mode": "PANEL", "width": 8, "total_tokens": 4_500_000, "sealed": True},
        {"mode": "PANEL", "width": 8, "total_tokens": 4_400_000, "sealed": True},
    ]
    ignored_raw = estimate_usage(request=request, roster=roster, samples=raw)
    assert ignored_raw["history"] == "absent"
    assert ignored_raw["measured_on"] == "2026-09-07"
    from_sealed = estimate_usage(request=request, roster=roster, samples=sealed)
    assert from_sealed["history"] == "sealed"
    assert from_sealed["measured_on"] is None
    assert from_sealed["projected_total"] > 0
    assert from_sealed["exceeds_ceiling"] is False


def test_estimate_keeps_batches_distinct_from_panel() -> None:
    roster = {"members": [{"member_id": "a"}, {"member_id": "b"}]}
    panel = validate_research_request(_base_request(mode="PANEL", search_plan={"default": "web_first"})).to_dict()
    batches = validate_research_request(_base_request(mode="BATCHES", search_plan={"default": "web_first"})).to_dict()
    samples = [
        {"mode": "PANEL", "width": 4, "total_tokens": 8_000_000, "sealed": True},
        {"mode": "BATCHES", "width": 4, "total_tokens": 400_000, "sealed": True},
    ]
    panel_est = estimate_usage(request=panel, roster={"members": [{}] * 4}, samples=samples)
    batch_est = estimate_usage(request=batches, roster={"members": [{}] * 4}, samples=samples)
    assert panel_est["projected_total"] > batch_est["projected_total"]
    assert panel_est["mode"] == "PANEL"
    assert batch_est["mode"] == "BATCHES"


def test_estimate_without_roster_named_error() -> None:
    request = validate_research_request(_base_request()).to_dict()
    with pytest.raises(IntakeError) as raised:
        estimate_usage(request=request, roster=None)
    assert raised.value.code == "USAGE_ESTIMATE_ROSTER_REQUIRED"


def test_estimate_cli_nonzero_without_ack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    roster = minimal_qualified_roster(roster_id="est-cli")
    req_path = tmp_path / "request.json"
    roster_path = tmp_path / "roster.json"
    req_path.write_text(
        json.dumps(
            _base_request(
                usage_budget={"max_total_tokens": 1, "acknowledge_over_estimate": False}
            )
        ),
        encoding="utf-8",
    )
    roster_path.write_text(json.dumps(roster), encoding="utf-8")
    code = main(
        [
            "--root",
            str(tmp_path),
            "estimate",
            "--request",
            "@" + str(req_path),
            "--roster",
            "@" + str(roster_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["exceeds_ceiling"] is True
    assert payload["recommended_width"] == 4
    assert payload["history"] in {"absent", "sealed"}


def test_intake_usage_budget_exceeded_creates_no_archive(tmp_path: Path) -> None:
    ensure_minimal_roster_profile(tmp_path)
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    with pytest.raises(ServiceError) as raised:
        service.start_research(
            _base_request(usage_budget={"max_total_tokens": 1}),
            idempotency_key="over-budget",
            roster=minimal_qualified_roster(roster_id="over-budget"),
        )
    assert raised.value.code == USAGE_BUDGET_EXCEEDED
    assert not any(tmp_path.glob("rs_*"))
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").glob("*"))


def test_ack_over_estimate_allows_start(tmp_path: Path) -> None:
    ensure_minimal_roster_profile(tmp_path)
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    started = service.start_research(
        _base_request(
            usage_budget={"max_total_tokens": 1, "acknowledge_over_estimate": True}
        ),
        idempotency_key="ack-budget",
        roster=minimal_qualified_roster(roster_id="ack-budget"),
    )
    assert started["run_id"]
    assert started["usage_estimate"]["acknowledge_over_estimate"] is True


def _panel_with_usage(
    tmp_path: Path,
    *,
    suffix: str,
    ceiling: int,
    tokens: int | None,
    members: int = 2,
) -> tuple[Any, ScriptedProvider]:
    snapshots = [
        candidate_profile(profile_id=f"fixture-{suffix}-{index}", capability="DISCOVERY")
        for index in range(members)
    ]
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(item, member_id=f"member-{index}")
            for index, item in enumerate(snapshots)
        ],
        selection_reason="Usage-budget cutoff fixture.",
        panel_non_substitutability_reason="Distinct fixture members.",
    )
    payload = validate_research_request(
        {
            **dyn_request(mode="PANEL"),
            "usage_budget": {"max_total_tokens": ceiling},
        }
    ).to_dict()

    def script(invocation: ProviderInvocation) -> dict[str, Any]:
        envelope = _librarian_envelope(
            f"https://example.test/{invocation.attempt_id}",
            "Primary names the pipeline.",
            source_id=invocation.attempt_id,
            claim_id=invocation.attempt_id,
        )
        if tokens is None:
            envelope["usage_unobserved"] = True
            return envelope
        envelope["usage"] = {
            "input_tokens": tokens - 1,
            "output_tokens": 1,
            "total_tokens": tokens,
        }
        return envelope

    provider = ScriptedProvider(script)
    lookup = {
        (item["profile_id"], item["version"]): item for item in snapshots
    }
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=lambda pid, ver, sha: lookup[(pid, ver)],
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(payload, f"run-{suffix}", roster=roster)
    return result, provider


def test_runtime_cutoff_after_each_retrieved_attempt(tmp_path: Path) -> None:
    result, provider = _panel_with_usage(
        tmp_path, suffix="cutoff", ceiling=100, tokens=80, members=3
    )
    assert result.state == "COMPLETED"
    assert result.stop_reason == "USAGE_BUDGET_EXHAUSTED"
    # CLIENT_SELECTED stays parallel: in-flight members may overshoot.
    assert 1 <= len(provider.invocations) <= 3
    assert result.telemetry.get("stopped_by_budget") is True
    assert int(result.telemetry.get("budget_observed_tokens") or 0) >= 80
    retry_attempts = [
        attempt
        for attempt in result.attempts
        if getattr(attempt, "retry_of_attempt_id", None)
    ]
    assert retry_attempts == []


def test_missing_usage_does_not_count_as_zero(tmp_path: Path) -> None:
    result, provider = _panel_with_usage(
        tmp_path, suffix="missing", ceiling=10_000, tokens=None, members=3
    )
    assert result.stop_reason == "USAGE_UNOBSERVED"
    assert result.telemetry.get("budget_usage_missing") is True
    assert result.telemetry.get("budget_observed_tokens", 0) == 0
    retry_attempts = [
        attempt
        for attempt in result.attempts
        if getattr(attempt, "retry_of_attempt_id", None)
    ]
    assert retry_attempts == []


def test_ack_does_not_disable_runtime_cutoff(tmp_path: Path) -> None:
    snapshots = [
        candidate_profile(profile_id=f"fixture-ackrt-{index}", capability="DISCOVERY")
        for index in range(2)
    ]
    roster = build_roster(
        roster_id="offline-ackrt",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(item, member_id=f"member-{index}")
            for index, item in enumerate(snapshots)
        ],
        selection_reason="Ack does not skip runtime.",
        panel_non_substitutability_reason="Two members.",
    )
    payload = validate_research_request(
        {
            **dyn_request(mode="PANEL"),
            "usage_budget": {
                "max_total_tokens": 50,
                "acknowledge_over_estimate": True,
            },
        }
    ).to_dict()

    def script(invocation: ProviderInvocation) -> dict[str, Any]:
        envelope = _librarian_envelope(
            f"https://example.test/{invocation.attempt_id}",
            "Primary names the pipeline.",
            source_id=invocation.attempt_id,
            claim_id=invocation.attempt_id,
        )
        envelope["usage"] = {"input_tokens": 49, "output_tokens": 1, "total_tokens": 50}
        return envelope

    provider = ScriptedProvider(script)
    lookup = {(item["profile_id"], item["version"]): item for item in snapshots}
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=lambda pid, ver, sha: lookup[(pid, ver)],
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(payload, "run-ackrt", roster=roster)
    assert result.stop_reason == "USAGE_BUDGET_EXHAUSTED"
    assert 1 <= len(provider.invocations) <= 2


def test_128_members_start_without_explicit_budget_creates_no_run(
    tmp_path: Path,
) -> None:
    from tests.test_specialist_profiles import profile as make_profile
    from research_swarm.profiles import ProfileRegistry

    first = make_profile(profile_id="width-a", capability="DISCOVERY")
    second = make_profile(profile_id="width-b", capability="ADVERSARIAL_CHECK")
    registry = ProfileRegistry(tmp_path / "profile-registry")
    registry.register(first)
    registry.register(second)
    members = []
    for index in range(128):
        snap = first if index % 2 == 0 else second
        members.append(_member_from_snapshot(snap, member_id=f"m{index}"))
    roster = build_roster(
        roster_id="width-128",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=members,
        selection_reason="Width rule fixture.",
        panel_non_substitutability_reason="Two profile ids across 128 members.",
    )
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    with pytest.raises(ServiceError) as raised:
        service.start_research(
            _base_request(mode="PANEL"),
            idempotency_key="width-128",
            roster=roster,
        )
    assert raised.value.code == USAGE_BUDGET_EXCEEDED
    assert not any(tmp_path.glob("rs_*"))


def test_usage_table_script_reads_synthetic_receipt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.usage_table_from_sealed_runs import main as table_main

    run_dir = tmp_path / "rs_fake"
    (run_dir / "final").mkdir(parents=True)
    (run_dir / "final" / "run-receipt.v1.json").write_text(
        json.dumps(
            {
                "roster_members": [{"member_id": "a"}, {"member_id": "b"}],
                "provider_receipts": [{"total_tokens": 1000}, {"total_tokens": 2000}],
            }
        ),
        encoding="utf-8",
    )
    assert table_main(["--run", str(run_dir)]) == 2
    err = capsys.readouterr().err.lower()
    assert "recorded seal" in err or "unsealed" in err


def test_8_member_web_first_default_budget_is_under_ceiling() -> None:
    roster = {"members": [{}] * 8}
    request = validate_research_request(_base_request(mode="PANEL", search_plan={"default": "web_first"})).to_dict()
    estimate = estimate_usage(request=request, roster=roster, samples=None)
    assert estimate["exceeds_ceiling"] is False
    assert estimate["projected_total"] < DEFAULT_USAGE_CEILING_TOKENS


def _usage_envelope() -> dict[str, Any]:
    envelope = _librarian_envelope(
        "https://example.test/primary",
        "Primary names the pipeline.",
    )
    envelope["usage"] = {"input_tokens": 90, "output_tokens": 10, "total_tokens": 100}
    return envelope


def test_collect_samples_rejects_receipt_that_only_matches_sqlite(
    tmp_path: Path,
) -> None:
    from research_swarm.usage_budget import collect_sealed_usage_samples
    from tests.test_issue_118_verified_reads import (
        _rewrite_file_and_artifact_index,
        _service,
    )

    def script(_invocation):
        return _usage_envelope()

    service, roster = _service(tmp_path, script)
    started = service.start_research(
        _base_request(),
        idempotency_key="sample-parent",
        roster=roster,
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "COMPLETED"
    before = collect_sealed_usage_samples(service.catalog, "owner", "client")
    assert any(row["run_id"] == started["run_id"] for row in before)
    _rewrite_file_and_artifact_index(
        service, started["run_id"], "final/run-receipt.v1.json", "run-receipt-v1"
    )
    after = collect_sealed_usage_samples(service.catalog, "owner", "client")
    assert all(row["run_id"] != started["run_id"] for row in after)


def test_continue_over_budget_creates_no_child_run(tmp_path: Path) -> None:
    ensure_minimal_roster_profile(tmp_path)
    roster = minimal_qualified_roster(roster_id="cont-roster")
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    started = service.start_research(
        _base_request(usage_budget={"max_total_tokens": 1, "acknowledge_over_estimate": True}),
        idempotency_key="cont-parent",
        roster=roster,
    )
    with pytest.raises(ServiceError) as raised:
        service.continue_research(
            started["run_id"],
            _base_request(usage_budget={"max_total_tokens": 1}),
            idempotency_key="cont-child",
            roster=roster,
        )
    assert raised.value.code == USAGE_BUDGET_EXCEEDED
    child_dirs = [path for path in tmp_path.glob("rs_*") if path.name != started["run_id"]]
    assert child_dirs == []


def test_checkpoint_restore_includes_stored_tokens_and_halts(
    tmp_path: Path,
) -> None:
    from research_swarm.controller import ControlledCrash

    checkpoints: list[dict[str, Any]] = []
    crashed = False

    snapshots = [
        candidate_profile(profile_id="restore-a", capability="DISCOVERY"),
        candidate_profile(profile_id="restore-b", capability="ADVERSARIAL_CHECK"),
    ]
    roster = build_roster(
        roster_id="offline-restore",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(item, member_id=f"member-{index}")
            for index, item in enumerate(snapshots)
        ],
        selection_reason="Recovery budget fixture.",
        panel_non_substitutability_reason="Two members.",
    )
    payload = validate_research_request(
        {**dyn_request(mode="PANEL"), "usage_budget": {"max_total_tokens": 100}}
    ).to_dict()
    lookup = {(item["profile_id"], item["version"]): item for item in snapshots}

    def script(invocation: ProviderInvocation) -> dict[str, Any]:
        envelope = _librarian_envelope(
            f"https://example.test/{invocation.attempt_id}",
            "Primary names the pipeline.",
            source_id=invocation.attempt_id,
            claim_id=invocation.attempt_id,
        )
        envelope["usage"] = {"input_tokens": 99, "output_tokens": 1, "total_tokens": 100}
        return envelope

    def crash(point: str, _: dict[str, Any]) -> None:
        nonlocal crashed
        if point == "after_retrieval_before_merge" and not crashed:
            crashed = True
            raise ControlledCrash(point)

    with pytest.raises(ControlledCrash):
        ResearchController(
            ScriptedProvider(script),
            RetentionStore(tmp_path),
            profile_selection_sink=profile_sink,
            profile_lookup=lambda pid, ver, sha: lookup[(pid, ver)],
            capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
            checkpoint_sink=lambda value: checkpoints.append(dict(value)),
            fault_injector=crash,
        ).execute(payload, "run-restore", roster=roster)
    provider = ScriptedProvider(script)
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=lambda pid, ver, sha: lookup[(pid, ver)],
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(payload, "run-restore", roster=roster, checkpoint=checkpoints[-1])
    assert result.stop_reason == "USAGE_BUDGET_EXHAUSTED"
    assert provider.invocations == []
    assert int(result.telemetry.get("budget_observed_tokens") or 0) >= 100


def test_identical_start_research_replays_same_run(tmp_path: Path) -> None:
    from research_swarm.campaign_policy import campaign_policy_digest

    ensure_minimal_roster_profile(tmp_path)
    roster = minimal_qualified_roster(roster_id="idemp-roster")
    policy = {
        "max_runs": 8,
        "max_members_per_run": 16,
        "max_physical_sessions": 24,
        "max_wall_s": 3600,
        "max_total_tokens": 50_000_000,
    }
    request = _base_request(
        search_plan={"default": "web_first"},
        campaign={
            "id": "cmp_idemp",
            "cell_slot": "cell-1",
            "policy": policy,
            "policy_digest": campaign_policy_digest(policy),
        }
    )
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    first = service.start_research(request, idempotency_key="same-start", roster=roster)
    second = service.start_research(request, idempotency_key="same-start", roster=roster)
    assert first["run_id"] == second["run_id"]
    snap = service.catalog.campaign_capacity_snapshot(
        owner_id="owner", client_id="codex", campaign_id="cmp_idemp"
    )
    assert snap["reserved"]["runs"] == 1
