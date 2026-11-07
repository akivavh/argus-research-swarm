"""The native worker is explicit, bounded and does not promote native verdicts."""

from copy import deepcopy

import pytest

from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError


def request(**changes):
    value = {
        "question": "Which retained native workflow artifacts establish completion?",
        "deliverable": "A source-bound evidence ledger with explicit gaps.",
        "mode": "SINGLE",
        "native_workflow": {"breadth": 2, "agent_budget": 6},
        "usage_budget": {"max_total_tokens": 10000, "ceiling_source": "explicit"},
    }
    value.update(changes)
    return value


def test_native_selection_is_sealed_and_default_request_stays_unchanged():
    original = request()
    sealed = validate_research_request(original).to_dict()
    assert sealed["native_workflow"] == original["native_workflow"]
    assert sealed["schema_version"] == "research-request.v1.4"
    original["native_workflow"]["breadth"] = 6
    assert sealed["native_workflow"]["breadth"] == 2
    plain = request()
    plain.pop("native_workflow")
    normal = validate_research_request(plain).to_dict()
    assert "native_workflow" not in normal
    assert normal["schema_version"] == "research-request.v1.3"


@pytest.mark.parametrize("selection", [
    None, False, {}, {"breadth": 1, "agent_budget": 6},
    {"breadth": 7, "agent_budget": 11}, {"breadth": True, "agent_budget": 6},
    {"breadth": 2, "agent_budget": 0}, {"breadth": 2, "agent_budget": True},
    {"breadth": 2, "agent_budget": 6, "script": "custom.rhai"},
])
def test_invalid_native_selection_is_rejected_before_dispatch(selection):
    with pytest.raises(IntakeError, match="native_workflow"):
        validate_research_request(request(native_workflow=selection))


@pytest.mark.parametrize("changes", [
    {"mode": "PANEL"}, {"mode": "AUTO"}, {"retrieval": "none"},
    {"usage_budget": None},
    {"branch_budget": {"max_total": 1, "max_per_lens": 1, "max_waves": 1}},
    {"verification": {
        "mode": "adversarial", "sample": {"max_claims": 1},
        "budget": {"max_attempts": 1, "max_claims_per_attempt": 1},
        "profile_id": "verifier", "profile_version": "1.0.0",
        "profile_content_sha256": "a" * 64,
    }},
])
def test_native_spike_rejects_unqualified_execution_contracts(changes):
    with pytest.raises(IntakeError, match="native_workflow"):
        validate_research_request(request(**deepcopy(changes)))
