"""Issue #230: continue a preset run without re-authoring its roster."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from research_swarm.adversarial_verification import normalize_verification
from research_swarm.campaign_policy import normalize_campaign
from research_swarm.catalog import Catalog
from research_swarm.context_budget import normalize_context_budget
from research_swarm.intake import ALLOWED_FIELDS, validate_research_request
from research_swarm.lots import normalize_lots
from research_swarm.mcp_server import create_server
from research_swarm.models import (
    IntakeError,
    RouteValidationError,
    validate_branch_attempt,
    validate_evidence_branch,
    validate_pending_input_request,
    validate_research_input_binding,
)
from research_swarm.service import ResearchService, ServiceError
from research_swarm.tool_policy import normalize_tool_policy
from research_swarm.usage_budget import normalize_usage_budget
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_cli_mcp import FakeService

_EVERYDAY = "everyday-decision"
_OWNER_INPUTS = {
    "budget": "50 EUR",
    "location": "Germany",
    "constraints": "Standard",
    "as_of": "2026-09-06",
}
_DOC_POINTER = re.compile(r"research://docs/[\w./-]+\.md|docs/[\w./-]+\.md")
_REPO = Path(__file__).resolve().parents[1]


def _service(tmp_path: Path) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def _start_preset(tmp_path: Path) -> tuple[ResearchService, dict]:
    service = _service(tmp_path)
    started = service.start_research(
        {"question": "Which option should the owner pick?"},
        idempotency_key="preset-parent",
        preset=_EVERYDAY,
        owner_inputs=_OWNER_INPUTS,
    )
    return service, started


def test_continue_preset_run_inherits_roster_without_roster_args(tmp_path: Path) -> None:
    """A sealed preset roster is the default continuation roster."""

    service, started = _start_preset(tmp_path)
    parent_digest = started["roster_sha256"]
    archive = service.catalog.archive(started["run_id"])
    stored = json.loads((archive.path / "roster.v1.json").read_text(encoding="utf-8"))
    assert stored["roster_sha256"] == parent_digest

    continued = service.continue_research(
        started["run_id"],
        {
            "question": "Which option, now that the owner inputs are known?",
            "deliverable": "A short sourced decision.",
        },
        idempotency_key="continue-preset-inherit",
    )

    assert continued["run_id"] != started["run_id"]
    assert continued["roster_sha256"] == parent_digest
    child = json.loads(
        (service.catalog.archive(continued["run_id"]).path / "roster.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert child["roster_sha256"] == parent_digest


def test_continue_roster_arguments_still_override(tmp_path: Path) -> None:
    service, started = _start_preset(tmp_path)
    parent_digest = started["roster_sha256"]
    pinned = service.continue_research(
        started["run_id"],
        {"question": "Pin the same roster.", "deliverable": "A short note."},
        idempotency_key="continue-preset-sha",
        roster_sha256=parent_digest,
    )
    assert pinned["roster_sha256"] == parent_digest

    replacement = minimal_qualified_roster(roster_id="replacement-roster")
    assert replacement["roster_sha256"] != parent_digest
    replaced = service.continue_research(
        started["run_id"],
        {"question": "Use another roster.", "deliverable": "A short note."},
        idempotency_key="continue-preset-replace",
        roster=replacement,
    )
    assert replaced["roster_sha256"] == replacement["roster_sha256"]

    with pytest.raises(ServiceError) as mismatch:
        service.continue_research(
            started["run_id"],
            {"question": "Wrong pin.", "deliverable": "A short note."},
            idempotency_key="continue-preset-mismatch",
            roster_sha256="a" * 64,
        )
    assert mismatch.value.code == "ROSTER_MISMATCH"


def test_continue_without_a_prior_roster_names_this_tools_fix(tmp_path: Path) -> None:
    service = _service(tmp_path)
    record = service.catalog.start_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="cli",
        idempotency_key="no-roster-parent",
    )
    assert service.catalog.load_roster(record.run_id) is None

    with pytest.raises(ServiceError) as caught:
        service.continue_research(
            record.run_id,
            {"question": "follow-up", "deliverable": "d2"},
            idempotency_key="continue-no-roster",
        )

    message = caught.value.message
    assert caught.value.code == "ROSTER_REQUIRED"
    assert "roster_sha256=<prior>" in message
    for advanced in ("get_profile_template", "create_profile", "resolve_roster"):
        assert advanced not in message


def _accepted(message: str) -> str:
    assert "accepted fields:" in message
    return message.split("accepted fields:", 1)[1]


def test_unsupported_request_and_owner_context_fields_list_accepted_names() -> None:
    with pytest.raises(IntakeError) as request_error:
        validate_research_request(
            {"question": "q", "deliverable": "d", "language": "es"}
        )
    request_message = str(request_error.value)
    assert "['language']" in request_message
    request_accepted = _accepted(request_message)
    for name in sorted(ALLOWED_FIELDS):
        assert name in request_accepted

    with pytest.raises(IntakeError) as owner_error:
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "owner_context": [{"line": "the owner said this"}],
            }
        )
    owner_message = str(owner_error.value)
    assert "owner_context[0]" in owner_message
    assert "['line']" in owner_message
    owner_accepted = _accepted(owner_message)
    for name in ("statement", "provenance", "source_ref"):
        assert name in owner_accepted


def test_every_unsupported_fields_error_lists_accepted_fields() -> None:
    cases: list[tuple[str, object]] = []

    def _call(label: str, func, *args, **kwargs) -> None:
        with pytest.raises((IntakeError, RouteValidationError)) as caught:
            func(*args, **kwargs)
        message = str(caught.value)
        assert "accepted fields:" in message, message
        assert label in message
        cases.append((label, message))

    _call(
        "time_window",
        validate_research_request,
        {"question": "q", "deliverable": "d", "time_window": {"tz": "UTC"}},
    )
    _call(
        "branch_budget",
        validate_research_request,
        {"question": "q", "deliverable": "d", "branch_budget": {"waves": 1}},
    )
    _call(
        "preset",
        validate_research_request,
        {
            "question": "q",
            "deliverable": "d",
            "preset": {
                "preset_id": "everyday-decision",
                "version": "1",
                "content_sha256": "ab" * 32,
                "language": "es",
            },
        },
    )
    _call(
        "context_budget",
        normalize_context_budget,
        {"warn_threshold": 0.5, "extra": 1},
    )
    _call(
        "usage_budget",
        normalize_usage_budget,
        {"max_total_tokens": 10, "language": "es"},
    )
    _call("verification", normalize_verification, {"mode": "off", "extra": 1})
    _call(
        "verification.sample",
        normalize_verification,
        {
            "mode": "adversarial",
            "sample": {"max_claims": 1, "extra": 1},
            "budget": {"max_attempts": 1, "max_claims_per_attempt": 1},
            "profile_id": "p",
            "profile_version": "1",
            "profile_content_sha256": "ab" * 32,
        },
    )
    _call("campaign", normalize_campaign, {"id": "c", "cell_slot": "a", "extra": 1})
    _call(
        "campaign.policy",
        normalize_campaign,
        {"id": "c", "cell_slot": "a", "policy": {"max_runs": 1, "extra": 1}},
    )
    _call("tool_policy", normalize_tool_policy, {"allow": ["WebSearch"], "nope": 1})
    _call(
        "lots[0]",
        normalize_lots,
        [{"lot_id": "a", "extra": 1}],
        declared_local_sources=(),
        declared_seed_urls=(),
        mode="BATCHES",
    )
    _call("pending input request", validate_pending_input_request, {"extra": 1})
    _call("research input binding", validate_research_input_binding, {"extra": 1})
    _call("branch", validate_evidence_branch, {"extra": 1})
    _call("attempt", validate_branch_attempt, {"extra": 1})
    assert len(cases) == 15


def test_unsupported_fields_phrase_lives_only_in_the_helper() -> None:
    root = _REPO / "research_swarm"
    hits = sorted(
        path.name
        for path in root.rglob("*.py")
        if "contains unsupported fields" in path.read_text(encoding="utf-8")
    )
    assert hits == ["models.py"]


def test_mcp_doc_pointers_resolve_as_resources() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    default_server = create_server(service=FakeService())  # type: ignore[arg-type]
    default_uris = {str(item.uri) for item in asyncio.run(default_server.list_resources())}
    assert "research://docs/operating-model.md" in default_uris
    tools = asyncio.run(server.list_tools())
    resources = asyncio.run(server.list_resources())
    uris = {str(item.uri) for item in resources}
    pointers: set[str] = set()
    for tool in tools:
        pointers.update(_DOC_POINTER.findall(tool.description or ""))
    assert pointers
    for pointer in pointers:
        uri = pointer if pointer.startswith("research://") else f"research://{pointer}"
        assert uri in uris
        contents = list(asyncio.run(server.read_resource(uri)))
        assert len(contents) == 1
        body = getattr(contents[0], "content")
        text = body.decode("utf-8") if isinstance(body, bytes) else str(body)
        relative = uri.removeprefix("research://")
        assert text == (_REPO / relative).read_text(encoding="utf-8")
        assert text.strip()
