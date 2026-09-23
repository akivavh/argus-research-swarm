"""Issue #181: lot-less web BATCHES, empty roster delivery, lost branch ids."""

from __future__ import annotations

import json
from typing import Any

import pytest

from research_swarm.cli import main
from research_swarm.provider import ScriptedProvider
from research_swarm.roster_delivery import derive_roster_delivery
from research_swarm.service import ResearchService, ServiceError
from tests.test_batches_lots import _batches_roster, _controller
from tests.test_client_selected_controller import _execute_two_member_panel
from tests.test_dynamic_controller import output
from tests.test_issue_169_partial_roster import _seal


def _finished_empty() -> dict[str, Any]:
    return {
        "output": output(
            claims=[],
            sources=[],
            gaps=[],
            stop_reason="No novel useful next action remains.",
        )
    }


def test_web_batches_without_lots_is_rejected_before_a_run(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    roster, tracer = _batches_roster("eval-a", "eval-b")
    launched: list[str] = []
    built: list[ScriptedProvider] = []

    def provider_factory() -> ScriptedProvider:
        provider = ScriptedProvider(lambda _invocation: output())
        built.append(provider)
        return provider

    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=launched.append,
        provider_factory=provider_factory,
    )
    service.client_catalog.create_profile(tracer)
    request = {
        "question": "Which of these pages retain bytes?",
        "deliverable": "A source-bound answer.",
        "mode": "AUTO",
        "retrieval": "web",
        "seed_urls": ["https://example.com/one"],
    }

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            request,
            idempotency_key="issue-181-web-no-lots",
            roster=roster,
        )

    assert failure.value.code == "LOTS_REQUIRED"
    assert "eval-a" in failure.value.message
    assert "eval-b" in failure.value.message
    assert "seed_urls" in failure.value.message
    assert "local" in failure.value.message
    assert launched == []
    assert built == []
    assert service.list_runs()["runs"] == []

    code = main(
        [
            "start",
            "--question",
            request["question"],
            "--deliverable",
            request["deliverable"],
            "--mode",
            "BATCHES",
            "--retrieval",
            "web",
            "--seed-url",
            "https://example.com/one",
            "--idempotency-key",
            "issue-181-cli-no-lots",
            "--roster",
            json.dumps(roster),
        ],
        service=service,
    )
    assert code == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "LOTS_REQUIRED"
    assert "eval-a" in error["message"]
    assert "eval-b" in error["message"]
    assert "seed_urls" in error["message"]


def test_client_selected_with_zero_merged_members_is_blocked(tmp_path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path / "run",
        suffix="issue-181-empty",
        script={
            "branch:roster:librarian": [_finished_empty()],
            "branch:roster:red-team": [_finished_empty()],
        },
    )
    assert provider.invocations
    assert result.state == "BLOCKED"
    assert result.error["code"] == "ROSTER_DELIVERY_EMPTY"
    assert "0 of" in result.error["message"]
    assert "COMPLETED" in result.error["message"]

    _service, _terminal, _report, receipt = _seal(tmp_path / "seal", result)
    assert receipt["state"] == "BLOCKED"
    assert receipt["error"]["code"] == "ROSTER_DELIVERY_EMPTY"
    assert receipt["roster_delivery"]["declared"] == 2
    assert receipt["roster_delivery"]["merged"] == 0
    assert len(receipt["roster_delivery"]["lost_members"]) == 2


def test_lost_members_carry_their_own_branch_id() -> None:
    roster, tracer = _batches_roster("eval-a", "eval-b", "eval-c")
    urls = {
        "eval-a": "https://example.com/a",
        "eval-b": "https://example.com/b",
        "eval-c": "https://example.com/c",
    }

    def worker(_invocation):
        return output(
            claims=[],
            sources=[],
            gaps=[],
            stop_reason="No novel useful next action remains.",
        )

    result = _controller(ScriptedProvider(worker), tracer).execute(
        {
            "question": "Which pages retain bytes?",
            "deliverable": "A source-bound answer.",
            "mode": "BATCHES",
            "retrieval": "web",
            "seed_urls": list(urls.values()),
            "lots": [
                {
                    "lot_id": member_id,
                    "member_id": member_id,
                    "seed_urls": [url],
                }
                for member_id, url in urls.items()
            ],
        },
        "run-issue-181-branch-ids",
        roster=roster,
    )

    delivery = derive_roster_delivery(result.to_dict())
    lost = {row["role"]: row["branch_id"] for row in delivery["lost_members"]}
    assert lost == {
        "eval-a": "branch:roster:eval-a",
        "eval-b": "branch:roster:eval-b",
        "eval-c": "branch:roster:eval-c",
    }
    assert result.state == "BLOCKED"
    assert result.error["code"] == "ROSTER_DELIVERY_EMPTY"
