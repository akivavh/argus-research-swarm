"""The new host phase is unmeasured, never a zero-cost or sufficient-budget claim."""
from research_swarm.usage_budget import estimate_usage
import pytest


def test_x_led_estimate_reports_potential_members_and_an_incomplete_total():
    result = estimate_usage(request={"mode": "SINGLE", "search_plan": {"default": "x_first"}},
        roster={"members": [{"member_id": "lens"}]}, samples=[])
    assert result["known_projection_tokens"] > 0
    assert result["projection_scope"] == "discovery_plus_shared_retry_allowance"
    assert result["projection_complete"] is False
    assert result["host_cost_unmeasured"] is True
    assert result["projected_total"] is None and result["host_estimated_tokens"] is None
    assert result["budget_sufficiency"] == "unknown"
    assert result["host_followup"] == {"potential_member_ids": ["lens"], "target_count": None, "chunk_count": None}


def test_web_first_or_offline_estimate_does_not_invent_host_work():
    for changes in ({"search_plan": {"default": "web_first"}},
                    {"search_plan": {"default": "x_first"}, "retrieval": "none"}, {}):
        result = estimate_usage(request={"mode": "SINGLE", **changes},
            roster={"members": [{"member_id": "lens"}]}, samples=[])
        assert result["projection_complete"] is True
        assert result["host_cost_unmeasured"] is False
        assert result["projected_total"] == result["known_projection_tokens"] > 0


def test_only_x_led_members_form_potential_groups_not_expected_calls():
    result = estimate_usage(request={"mode": "PANEL", "search_plan": {
        "default": "web_first", "members": {"first": "x_first", "both": "parallel"}}},
        roster={"members": [{"member_id": mid} for mid in ("first", "both", "web")]}, samples=[])
    assert result["host_followup"]["potential_member_ids"] == ["both", "first"]
    assert result["host_followup"]["target_count"] is None
    assert result["host_followup"]["chunk_count"] is None


def test_campaign_start_rejects_incomplete_estimate_before_reserving(tmp_path, monkeypatch):
    from research_swarm.service import ResearchService, ServiceError
    from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
    from tests.test_issue_120_campaign_reservations import _campaign
    ensure_minimal_roster_profile(tmp_path)
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    def forbidden(**_kwargs):
        raise AssertionError("An incomplete host projection cannot reserve a campaign")
    monkeypatch.setattr(service.catalog, "reserve_campaign_start", forbidden)
    with pytest.raises(ServiceError) as error:
        service.start_research({"question": "Argus host budget", "deliverable": "Bounded evidence",
            "campaign": _campaign()}, roster=minimal_qualified_roster(), idempotency_key="unmeasured-host")
    assert error.value.code == "HOST_COST_UNMEASURED"
    assert not service.catalog.list_runs(owner_id="owner", client_id="client")


def test_cell_admission_preserves_unknown_instead_of_zero_or_known_component():
    from research_swarm.campaign_policy import CampaignReservationError
    from research_swarm.usage_budget import refuse_cells_exceeding_remaining_tokens
    with pytest.raises(CampaignReservationError) as error:
        refuse_cells_exceeding_remaining_tokens(remaining=100_000_000, estimates=[{
            "stage_id": "C0", "projected_total": None, "known_projection_tokens": 100,
            "projection_complete": False, "host_cost_unmeasured": True}])
    assert error.value.code == "HOST_COST_UNMEASURED"


def test_prepare_forwards_incomplete_projection_to_existing_cell_guard():
    from research_swarm.live_campaign import _refuse_over_budget_prepare_cells, LiveCampaignError
    campaign = {"max_total_tokens": 100_000_000, "stages": [{"stage_id": "C0",
        "maximum_provider_sessions": 2, "input": {"request": {
            "question": "Argus host budget", "deliverable": "Bounded evidence"}}}]}
    with pytest.raises(LiveCampaignError) as error:
        _refuse_over_budget_prepare_cells(campaign)
    assert error.value.code == "HOST_COST_UNMEASURED"
    campaign["stages"][0]["input"]["request"]["search_plan"] = {"default": "web_first"}
    _refuse_over_budget_prepare_cells(campaign)


def test_missing_campaign_token_cap_cannot_admit_an_unmeasured_host_cell():
    from research_swarm.live_campaign import _refuse_over_budget_prepare_cells, LiveCampaignError
    campaign = {"stages": [{"stage_id": "C0", "maximum_provider_sessions": 2,
        "input": {"request": {"question": "Argus host budget", "deliverable": "Bounded evidence"}}}]}
    with pytest.raises(LiveCampaignError) as error:
        _refuse_over_budget_prepare_cells(campaign)
    assert error.value.code == "HOST_COST_UNMEASURED"


@pytest.mark.parametrize("override", ["x_first", "parallel"])
@pytest.mark.parametrize("token_cap", [None, 100_000_000])
def test_unbound_member_overlays_leave_host_cost_unknown_and_block_cells(override, token_cap):
    from research_swarm.live_campaign import _refuse_over_budget_prepare_cells, LiveCampaignError
    plan = {"default": "web_first", "members": {"lens": override}}
    request = {"question": "Argus member overlay cost", "deliverable": "Exact evidence", "mode": "PANEL", "search_plan": plan}
    estimate = estimate_usage(request=request, roster={"members": [{}, {}]}, samples=[])
    campaign = {"stages": [{"stage_id": "C0", "maximum_provider_sessions": 2, "input": {"request": request}}]}
    if token_cap is not None:
        campaign["max_total_tokens"] = token_cap
    with pytest.raises(LiveCampaignError) as error:
        _refuse_over_budget_prepare_cells(campaign)
    assert error.value.code == "HOST_COST_UNMEASURED"
    assert estimate["projection_complete"] is False and estimate["host_cost_unmeasured"] is True
    assert estimate["projected_total"] is None and estimate["potential_host_member_count"] is None
    assert estimate["host_followup"]["potential_member_ids"] == []


def test_width_only_web_overlays_and_offline_contracts_do_not_invent_host_cost():
    for changes in ({"search_plan": {"default": "web_first", "members": {"lens": "web_first"}}},
                    {"search_plan": {"default": "web_first", "members": {"lens": "x_first"}}, "retrieval": "none"},
                    {"search_plan": {"default": "web_first", "members": {"lens": "parallel"}}, "mode": "BATCHES"}, {}):
        estimate = estimate_usage(request={"mode": "PANEL", **changes}, roster={"members": [{}, {}]}, samples=[])
        assert estimate["projection_complete"] is True and estimate["host_cost_unmeasured"] is False
        assert estimate["projected_total"] > 0
