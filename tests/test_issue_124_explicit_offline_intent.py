"""Issue #124: offline intent is declared, never inferred from attachments.

Outside BATCHES a request with local documents and no seed URLs used to be
forced to ``TOOL_CONTRACT_NONE``, so adding context removed discovery. These
tests pin the replacement contract: ``retrieval`` on research-request.v1 is the
only way to reach an offline dispatch outside BATCHES, and the receipt reports
the tools the run actually dispatched.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.cli import main
from research_swarm.controller import ControllerError, ResearchController
from research_swarm.intake import retrieval_intake_notice, validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    ProviderInvocation,
    ScriptedProvider,
    TOOL_CONTRACT_NONE,
    TOOL_CONTRACT_WEB,
)
from research_swarm.roster import build_roster, derive_lens_origin
from research_swarm.service import ResearchService, ServiceError
from research_swarm.tool_policy import NATIVE_RESEARCH_TOOLS
from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE, minimal_qualified_roster
from tests.test_batches_lots import (
    _batches_roster,
    _bundle,
    _lookup,
    _panel_roster,
    _single_roster,
)
from tests.test_client_selected_controller import profile_sink
from tests.test_dynamic_controller import claim, output
from tests.test_tool_policy_source_origin import _seal_receipt


def _controller(
    provider: ScriptedProvider, profiles: tuple[dict[str, Any], ...]
) -> ResearchController:
    return ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(item["profile_id"], item["version"]): item for item in profiles}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    )


def _digest_worker(seen: dict[str, str]):
    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        seen[branch_id] = invocation.tool_contract
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(claims=[claim(f"c-{branch_id}", None, text, text[:12])])

    return worker


def _service(tmp_path: Path) -> ResearchService:
    return ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        launcher=lambda _: None,
    )


def _attached(tmp_path: Path) -> str:
    path = tmp_path / "brief.md"
    path.write_text("The attached brief names the vendor.\n", encoding="utf-8")
    return str(path)


# --- point 4: dispatch keeps the search surface unless offline is declared ---


def test_panel_with_attachments_and_no_seeds_keeps_the_web_contract() -> None:
    roster, librarian, red_team = _panel_roster()
    bundle = _bundle([("brief.md", "The attached brief names the vendor.")])
    seen: dict[str, str] = {}

    result = _controller(
        ScriptedProvider(_digest_worker(seen)), (librarian, red_team)
    ).execute(
        {
            "question": "Research the vendor with the attached brief as context.",
            "deliverable": "Cited brief.",
            "mode": "PANEL",
            "local_sources": ["brief.md"],
            "seed_urls": [],
        },
        "run-issue124-panel-web",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen
    assert set(seen.values()) == {TOOL_CONTRACT_WEB}


def test_panel_attachments_declaring_retrieval_none_dispatches_no_tools() -> None:
    roster, librarian, red_team = _panel_roster()
    bundle = _bundle([("brief.md", "The attached brief names the vendor.")])
    seen: dict[str, str] = {}

    result = _controller(
        ScriptedProvider(_digest_worker(seen)), (librarian, red_team)
    ).execute(
        {
            "question": "Digest the attached brief.",
            "deliverable": "Digest.",
            "mode": "PANEL",
            "retrieval": "none",
            "local_sources": ["brief.md"],
            "seed_urls": [],
        },
        "run-issue124-panel-none",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen
    assert set(seen.values()) == {TOOL_CONTRACT_NONE}


def test_single_with_attachments_and_no_seeds_keeps_the_web_contract() -> None:
    roster, tracer = _single_roster()
    bundle = _bundle([("session.md", "The assigned session delegated the patch.")])
    seen: dict[str, str] = {}

    result = _controller(ScriptedProvider(_digest_worker(seen)), (tracer,)).execute(
        {
            "question": "Research the vendor with the attached session as context.",
            "deliverable": "Cited brief.",
            "mode": "SINGLE",
            "local_sources": ["session.md"],
            "seed_urls": [],
        },
        "run-issue124-single-web",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen["branch:roster:principal"] == TOOL_CONTRACT_WEB


def test_batches_keeps_the_documented_attachment_inference() -> None:
    """The lot-level inference is documented for BATCHES and stays."""

    roster, tracer = _batches_roster("lot-a", "lot-b")
    bundle = _bundle([("a.md", "Session A delegated."), ("b.md", "Session B replaced.")])
    seen: dict[str, str] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        seen[branch_id] = invocation.tool_contract
        if not invocation.local_source_documents:
            return output(claims=[claim("synthesis", None, "A and B differ.", None)])
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(claims=[claim(f"c-{branch_id}", None, text, text[:8])])

    result = _controller(ScriptedProvider(worker), (tracer,)).execute(
        {
            "question": "Digest.",
            "deliverable": "Digest.",
            "mode": "BATCHES",
            "local_sources": ["a.md", "b.md"],
            "lots": [
                {"lot_id": "lot-a", "local_sources": ["a.md"]},
                {"lot_id": "lot-b", "local_sources": ["b.md"]},
            ],
        },
        "run-issue124-batches-none",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen["branch:roster:lot-a"] == TOOL_CONTRACT_NONE
    assert seen["branch:roster:lot-b"] == TOOL_CONTRACT_NONE


# --- point 1: the intent is validated and sealed ---


def test_retrieval_defaults_to_web_and_is_sealed_on_the_request() -> None:
    parsed = validate_research_request(
        {"question": "What changed?", "deliverable": "Cited brief."}
    )
    assert parsed.retrieval == "web"
    assert parsed.to_dict()["retrieval"] == "web"


def test_declared_retrieval_none_survives_intake() -> None:
    parsed = validate_research_request(
        {
            "question": "Digest the attached brief.",
            "deliverable": "Digest.",
            "retrieval": "none",
        }
    )
    assert parsed.retrieval == "none"
    assert parsed.to_dict()["retrieval"] == "none"


def test_unsupported_retrieval_value_is_rejected() -> None:
    with pytest.raises(IntakeError) as excinfo:
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "retrieval": "offline",
            }
        )
    assert "retrieval" in str(excinfo.value)


def test_controller_rejects_an_unsupported_retrieval_value() -> None:
    roster, tracer = _single_roster()
    bundle = _bundle([("session.md", "The assigned session delegated the patch.")])

    with pytest.raises(ControllerError) as excinfo:
        _controller(ScriptedProvider([]), (tracer,)).execute(
            {
                "question": "Digest the assigned session.",
                "deliverable": "Digest.",
                "mode": "SINGLE",
                "retrieval": "offline",
                "local_sources": ["session.md"],
            },
            "run-issue124-bad-retrieval",
            roster=roster,
            local_source_bundle=bundle,
        )
    assert "retrieval" in str(excinfo.value)


def test_retrieval_none_with_seed_urls_is_rejected() -> None:
    with pytest.raises(IntakeError) as excinfo:
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "retrieval": "none",
                "seed_urls": ["https://example.com/a"],
            }
        )
    assert "retrieval" in str(excinfo.value)


def test_sealed_request_carries_the_resolved_retrieval(tmp_path: Path) -> None:
    started = _service(tmp_path).start_research(
        {
            "question": "Research the vendor with the attached brief as context.",
            "deliverable": "Cited brief.",
            "local_sources": [_attached(tmp_path)],
        },
        idempotency_key="issue124-sealed",
        roster=minimal_qualified_roster(),
    )
    archived = json.loads(
        (tmp_path / "runs" / started["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert archived["retrieval"] == "web"


# --- point 2: intake warns on the ambiguous shape ---


def test_intake_warns_on_attachments_without_seeds_or_declared_retrieval(
    tmp_path: Path,
) -> None:
    started = _service(tmp_path).start_research(
        {
            "question": "Research the vendor with the attached brief as context.",
            "deliverable": "Cited brief.",
            "local_sources": [_attached(tmp_path)],
        },
        idempotency_key="issue124-warn",
        roster=minimal_qualified_roster(),
    )
    block = started["retrieval"]
    assert block["schema_version"] == "retrieval-intent.v1"
    assert block["declared"] is False
    assert block["effective"] == "web"
    assert block["warned"] is True
    assert "retrieval" in block["warning"]


def test_declared_offline_intent_is_not_warned(tmp_path: Path) -> None:
    started = _service(tmp_path).start_research(
        {
            "question": "Digest the attached brief.",
            "deliverable": "Digest.",
            "retrieval": "none",
            "local_sources": [_attached(tmp_path)],
        },
        idempotency_key="issue124-declared",
        roster=minimal_qualified_roster(),
    )
    block = started["retrieval"]
    assert block["declared"] is True
    assert block["effective"] == "none"
    assert block["warned"] is False
    assert "warning" not in block


def test_attachments_with_seed_urls_are_not_warned(tmp_path: Path) -> None:
    started = _service(tmp_path).start_research(
        {
            "question": "Research the vendor with the attached brief as context.",
            "deliverable": "Cited brief.",
            "local_sources": [_attached(tmp_path)],
            "seed_urls": ["https://example.com/vendor"],
        },
        idempotency_key="issue124-seeded",
        roster=minimal_qualified_roster(),
    )
    block = started["retrieval"]
    assert block["declared"] is False
    assert block["warned"] is False


def _batches_service_roster(*member_ids: str) -> dict[str, Any]:
    snapshot = MINIMAL_ROSTER_PROFILE
    focus = "Digest the assigned lot with retained evidence or an explicit gap."
    return build_roster(
        roster_id="issue124-batches-roster",
        topology="BATCHES",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            {
                "member_id": member_id,
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "mission": snapshot["mission"],
                "focus": focus,
                "starter_queries": ["controlled offline query"],
                "lens_origin": derive_lens_origin(snapshot.get("provenance")),
                "sharpened": True,
            }
            for member_id in member_ids
        ],
        selection_reason="Offline test roster; one member per declared lot.",
    )


def test_batches_attachments_without_seeds_are_not_warned(tmp_path: Path) -> None:
    first = tmp_path / "a.md"
    first.write_text("Session A delegated the patch.\n", encoding="utf-8")
    second = tmp_path / "b.md"
    second.write_text("Session B replaced the module.\n", encoding="utf-8")
    started = _service(tmp_path).start_research(
        {
            "question": "Digest each session.",
            "deliverable": "Digest.",
            "mode": "BATCHES",
            "local_sources": [str(first), str(second)],
            "lots": [
                {"lot_id": "lot-a", "local_sources": [str(first)]},
                {"lot_id": "lot-b", "local_sources": [str(second)]},
            ],
        },
        idempotency_key="issue124-batches-warn",
        roster=_batches_service_roster("lot-a", "lot-b"),
    )
    block = started["retrieval"]
    assert block["warned"] is False


# --- point 3: the receipt reports the dispatched tools ---


def test_receipt_tools_equal_the_dispatched_contract_not_web(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "Digest the attached brief.",
            "deliverable": "Digest.",
            "retrieval": "none",
            "tool_policy": {"deny": ["XSearch"]},
        },
        result_extra={
            "provider_receipts": [
                {
                    "attempt_id": "attempt:1",
                    "tool_contract": "NONE",
                    "tool_receipts": [],
                }
            ],
            "journal_events": [],
        },
        idempotency_key="issue124-receipt-none",
    )
    assert receipt["tool_policy"]["applied_native_tools"] == []
    block = receipt["capability_usage"]
    for name in NATIVE_RESEARCH_TOOLS:
        assert block["tools"][name]["authorized"] is False
    assert block["paper_search"]["authorized"] is False


def test_receipt_tools_follow_an_assigned_dispatch(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "Read the assigned page.",
            "deliverable": "Cited brief.",
            "tool_policy": {"deny": ["XSearch"]},
        },
        result_extra={
            "provider_receipts": [
                {
                    "attempt_id": "attempt:1",
                    "tool_contract": "ASSIGNED",
                    "tool_receipts": [],
                }
            ],
            "journal_events": [],
        },
        idempotency_key="issue124-receipt-assigned",
    )
    assert receipt["tool_policy"]["applied_native_tools"] == ["WebFetch"]
    block = receipt["capability_usage"]
    assert block["tools"]["WebFetch"]["authorized"] is True
    assert block["tools"]["WebSearch"]["authorized"] is False
    assert block["tools"]["XSearch"]["authorized"] is False


def test_receipt_tools_stay_web_when_the_run_dispatched_web(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "What did the vendor publish?",
            "deliverable": "Cited brief.",
            "tool_policy": {"deny": ["XSearch"]},
        },
        result_extra={
            "provider_receipts": [
                {
                    "attempt_id": "attempt:1",
                    "tool_contract": "WEB",
                    "tool_receipts": [],
                }
            ],
            "journal_events": [],
        },
        idempotency_key="issue124-receipt-web",
    )
    assert receipt["tool_policy"]["applied_native_tools"] == ["WebSearch", "WebFetch"]


def test_start_rejects_retrieval_none_with_seed_urls(tmp_path: Path) -> None:
    with pytest.raises(ServiceError) as excinfo:
        _service(tmp_path).start_research(
            {
                "question": "Digest the attached brief.",
                "deliverable": "Digest.",
                "retrieval": "none",
                "seed_urls": ["https://example.com/a"],
            },
            idempotency_key="issue124-contradiction",
            roster=minimal_qualified_roster(),
        )
    assert "retrieval" in str(excinfo.value)


class _CliStartService:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def start_research(self, request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        self.requests.append(request)
        return {"run_id": "rs_test", "state": "QUEUED", "poll_after_ms": 1000}


def _cli_start_argv(*extra: str) -> list[str]:
    return [
        "start",
        *extra,
        "--idempotency-key",
        "issue124-cli",
        "--roster",
        json.dumps(minimal_qualified_roster()),
    ]


def test_cli_retrieval_none_flag_is_copied_into_the_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    service = _CliStartService()
    code = main(
        _cli_start_argv(
            "--question",
            "Digest the attached brief.",
            "--local-source",
            _attached(tmp_path),
            "--retrieval",
            "none",
        ),
        service=service,  # type: ignore[arg-type]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    request = service.requests[0]
    assert request["retrieval"] == "none"
    notice = retrieval_intake_notice(request)
    assert notice["declared"] is True
    assert notice["effective"] == "none"
    assert notice["warned"] is False


def test_cli_omitted_retrieval_is_undeclared_normalized_web_and_warned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    service = _CliStartService()
    code = main(
        _cli_start_argv(
            "--question",
            "Research the vendor with the attached brief as context.",
            "--local-source",
            _attached(tmp_path),
        ),
        service=service,  # type: ignore[arg-type]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    request = service.requests[0]
    assert "retrieval" not in request
    notice = retrieval_intake_notice(request)
    assert notice["declared"] is False
    assert notice["effective"] == "web"
    assert notice["warned"] is True
    assert "retrieval" in notice["warning"]
    assert validate_research_request(request).retrieval == "web"


def test_cli_explicit_retrieval_web_is_declared_and_not_warned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    service = _CliStartService()
    code = main(
        _cli_start_argv(
            "--question",
            "Research the vendor with the attached brief as context.",
            "--local-source",
            _attached(tmp_path),
            "--retrieval",
            "web",
        ),
        service=service,  # type: ignore[arg-type]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    request = service.requests[0]
    assert request["retrieval"] == "web"
    notice = retrieval_intake_notice(request)
    assert notice["declared"] is True
    assert notice["effective"] == "web"
    assert notice["warned"] is False


def test_cli_request_json_keeps_declared_retrieval_when_flags_default_to_web(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = _CliStartService()
    payload = {
        "question": "Digest the attached brief.",
        "deliverable": "Digest.",
        "retrieval": "none",
    }
    code = main(
        _cli_start_argv("--request", json.dumps(payload)),
        service=service,  # type: ignore[arg-type]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert service.requests[0]["retrieval"] == "none"
    assert "question" in service.requests[0]


def test_cli_retrieval_none_with_seed_url_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        _cli_start_argv(
            "--question",
            "Digest the attached brief.",
            "--retrieval",
            "none",
            "--seed-url",
            "https://example.com/a",
        ),
        service=_service(tmp_path),
    )
    error = json.loads(capsys.readouterr().out)["error"]
    assert code == 2
    assert error["code"] == "INVALID_RESEARCH_REQUEST"
    assert "retrieval" in error["message"]
    assert "seed_urls" in error["message"]
