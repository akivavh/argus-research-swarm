"""An explicit owner ceiling survives preset expansion and public intake."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.cli import main
from research_swarm.intake import validate_research_request
from research_swarm.service import ServiceError
from tests.test_issue_189_presets import _service


PRESET = "source-first-question"
OWNER_INPUTS = {"as_of": "2026-11-02", "scope": "Argus tooling"}


def _request(*, acknowledge: bool = False) -> dict:
    return {
        "question": "Which existing mechanisms should Argus reuse?",
        "usage_budget": {
            "max_total_tokens": 1_000_000,
            "ceiling_source": "explicit",
            "acknowledge_over_estimate": acknowledge,
        },
    }


@pytest.mark.parametrize("acknowledge", [False, True])
def test_expansion_preserves_the_whole_explicit_budget(
    tmp_path: Path, acknowledge: bool,
) -> None:
    service, _ = _service(tmp_path)
    request = _request(acknowledge=acknowledge)
    before = json.loads(json.dumps(request))

    expanded = service.expand_preset(PRESET, request=request, owner_inputs=OWNER_INPUTS)

    assert expanded["request"]["usage_budget"] == before["usage_budget"]
    assert request == before
    assert expanded["preset"]["request_skeleton"]["usage_budget"]["max_total_tokens"] == 6_000_000


def test_omitted_budget_keeps_the_preset_default(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    expanded = service.expand_preset(
        PRESET, request={"question": "Argus mechanisms?"}, owner_inputs=OWNER_INPUTS,
    )
    assert expanded["request"]["usage_budget"]["max_total_tokens"] == 6_000_000


def test_null_budget_uses_the_preset_default_not_the_larger_global_default(
    tmp_path: Path,
) -> None:
    service, _ = _service(tmp_path)
    expanded = service.expand_preset(
        PRESET, request={"question": "Argus mechanisms?", "usage_budget": None},
        owner_inputs=OWNER_INPUTS,
    )
    parsed = validate_research_request(expanded["request"])
    assert parsed.usage_budget["max_total_tokens"] == 6_000_000


@pytest.mark.parametrize("budget", [{}, [], False, 0, "invalid"])
def test_invalid_explicit_budget_reaches_intake_instead_of_preset_default(
    tmp_path: Path, budget: object,
) -> None:
    service, launches = _service(tmp_path)
    with pytest.raises(ServiceError, match="usage_budget"):
        service.start_research(
            {"question": "Argus mechanisms?", "usage_budget": budget},
            preset=PRESET, owner_inputs=OWNER_INPUTS, idempotency_key="invalid-budget",
        )
    assert launches == []
    assert service.list_runs()["runs"] == []


def test_cli_estimate_and_start_keep_one_million_and_never_launch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    service, launches = _service(tmp_path)
    request = _request()
    args = [
        "--request", json.dumps(request), "--preset", PRESET,
        "--owner-input", "as_of=2026-11-02", "--owner-input", "scope=Argus tooling",
    ]

    assert main(["--root", str(service.root), "estimate", *args], service=service) == 2
    estimate = json.loads(capsys.readouterr().out)
    assert estimate["ceiling"] == 1_000_000
    assert estimate["exceeds_ceiling"] is True
    assert estimate["acknowledge_over_estimate"] is False

    assert main(
        ["--root", str(service.root), "start", *args, "--idempotency-key", "bounded-preset"],
        service=service,
    ) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "USAGE_BUDGET_EXCEEDED"
    assert "1000000" in error["message"]
    assert launches == []
    assert service.list_runs()["runs"] == []


def test_acknowledgement_preserves_the_runtime_ceiling_in_the_frozen_request(
    tmp_path: Path,
) -> None:
    service, launches = _service(tmp_path)
    request = _request(acknowledge=True)
    started = service.start_research(
        request, preset=PRESET, owner_inputs=OWNER_INPUTS, idempotency_key="ack-budget",
    )
    frozen = json.loads(
        (service.catalog.archive(started["run_id"]).path / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert frozen["usage_budget"] == request["usage_budget"]
    assert started["usage_estimate"]["ceiling"] == 1_000_000
    assert started["usage_estimate"]["acknowledge_over_estimate"] is True
    assert launches == [started["run_id"]]
