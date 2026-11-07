"""ADR-0045: AUTO can start without a roster, but only when asked in so many words.

ADR-0027 closed every roster-less start so a principal Grok session could not
invent the team. That also made the AUTO growth path unreachable from the live
surface: worker branch_proposals are discarded under CLIENT_SELECTED, and every
new run was CLIENT_SELECTED. These tests pin the one door that reopens and, just
as importantly, that it stays shut for everyone who does not ask.
"""

from __future__ import annotations

import pytest

from research_swarm.service import ResearchService, ServiceError

QUESTION = "What product risk in personal source-provenance analysis are we not seeing?"


def _request(**overrides):
    payload = {
        "schema_version": "research-request.v1",
        "question": QUESTION,
        "deliverable": "One opportunity or risk we are not seeing, with sources.",
        "mode": "AUTO",
    }
    payload.update(overrides)
    return payload


@pytest.fixture()
def service(tmp_path):
    return ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="test-auto-optin",
        launcher=lambda _run_id: None,
    )


def test_auto_without_roster_starts_legacy_dynamic_when_opted_in(service):
    started = service.start_research(
        _request(),
        idempotency_key="auto-optin-1",
        allow_controller_owned_topology=True,
    )

    assert started["selection_mode"] == "LEGACY_DYNAMIC"
    assert started["roster_sha256"] is None
    assert service.catalog.load_roster(started["run_id"]) is None


def test_auto_without_roster_is_refused_by_default(service):
    with pytest.raises(ServiceError) as excinfo:
        service.start_research(_request(), idempotency_key="auto-default-1")

    assert excinfo.value.code == "ROSTER_REQUIRED"
    assert "ResearchService.start_research" in excinfo.value.message
    assert "allow_controller_owned_topology=True" in excinfo.value.message
    assert "MCP" in excinfo.value.message
    assert "CLI" in excinfo.value.message


def test_opt_in_does_not_reach_the_client_selected_topologies(service):
    for mode in ("SINGLE", "BATCHES", "PANEL", "TEAM"):
        with pytest.raises(ServiceError) as excinfo:
            service.start_research(
                _request(mode=mode),
                idempotency_key=f"auto-optin-{mode}",
                allow_controller_owned_topology=True,
            )
        assert excinfo.value.code == "ROSTER_REQUIRED"
        assert mode in excinfo.value.message


def test_opt_in_is_ignored_when_a_roster_is_supplied(service, monkeypatch):
    """A supplied roster still governs; the flag cannot downgrade it."""

    captured: dict[str, object] = {}
    original = service.catalog.start_run

    def _spy(request, **kwargs):
        captured["roster"] = kwargs.get("roster")
        return original(request, **kwargs)

    monkeypatch.setattr(service.catalog, "start_run", _spy)

    with pytest.raises(ServiceError):
        # An invalid roster must still be rejected as a roster, never silently
        # dropped into the controller-owned path.
        service.start_research(
            _request(),
            idempotency_key="auto-optin-badroster",
            roster={"schema_version": "roster.v1", "selection_mode": "LEGACY_DYNAMIC"},
            allow_controller_owned_topology=True,
        )
    assert "roster" not in captured


def test_capabilities_advertises_the_opt_in(service):
    caps = service.capabilities()
    opt_in = caps["controller_owned_topology_opt_in"]

    assert caps["roster_required_for_start"] is True
    assert opt_in["mode"] == "AUTO"
    assert opt_in["default"] is False
    assert opt_in["selection_mode"] == "LEGACY_DYNAMIC"
    assert opt_in["parameter"] == "allow_controller_owned_topology"
    assert opt_in["reachable_from"] == "python_api_only"
    guidance = opt_in["guidance"]
    assert "MCP" in guidance
    assert "CLI" in guidance
    assert "do not accept" in guidance
