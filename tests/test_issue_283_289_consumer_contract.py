"""Consumers encounter reporting and deterministic-output limits at the boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.cli import main
from research_swarm.mcp_server import MCP_INSTRUCTIONS, START_RESEARCH_DESCRIPTION
from research_swarm.research_record import build_research_record, render_brief, render_report
from research_swarm.service import ResearchService, _build_issue_packet_markdown, _failed_branch_notice
from tests.test_issue_287_288_brief_provenance import _contract, _result
from tests.test_tool_policy_source_origin import _seal_receipt


DELIVERABLE = "Write the decision brief in Spanish. Begin with mantener/ajustar/cambiar/no evidencia suficiente."


def test_mcp_first_contact_names_reporting_and_output_limits() -> None:
    assert len(MCP_INSTRUCTIONS) <= 500
    for term in ("report anomalies", "COMPLETED", "templates", "issue-packet.md", "never edit", "authorized", "redacted"):
        assert term in MCP_INSTRUCTIONS
    assert "English" in START_RESEARCH_DESCRIPTION
    assert "request.deliverable" in START_RESEARCH_DESCRIPTION
    assert "does not certify" in START_RESEARCH_DESCRIPTION


@pytest.mark.parametrize("command", ["start", "get", "artifacts"])
def test_cli_help_names_consumer_reporting_without_launching(
    command: str, capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main([command, "--help"])
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "COMPLETED" in text
    assert "akivavh/argus-research-swarm" in "".join(text.split())
    assert "Do not edit Argus" in text
    if command == "start":
        assert "English" in text and "request.deliverable" in text


def test_failed_branch_notice_and_packet_name_the_issue_destination() -> None:
    rows = [{"code": "BROKEN", "branch_id": "lens", "attempt_id": "a", "message": "fixture"}]
    for text in (_failed_branch_notice(rows), _build_issue_packet_markdown("rs_fixture", rows)):
        assert "akivavh/argus-research-swarm" in text
        assert "issue" in text.casefold()


def test_completed_preset_retains_requested_deliverable_and_exposes_its_limit() -> None:
    result = _result()
    result["request"] = {"deliverable": DELIVERABLE, "preset": {"preset_id": "source-first-question"}}
    record = build_research_record(
        result, state="COMPLETED", contract_document=_contract(),
        failure_notice="", inaccessible_audit_notice="",
    )
    assert record["request"]["deliverable"] == DELIVERABLE
    assert record["output_contract"]["language"] == "en"
    assert record["output_contract"]["deliverable_satisfaction"] == "not_assessed"
    assert record["output_contract"]["custom_report_structure"] is False
    limitations = [row for row in record["limitations"] if row["kind"] == "deliverable_contract"]
    assert len(limitations) == 1
    assert "English" in limitations[0]["text"]
    assert "request.deliverable" in limitations[0]["text"]
    for text in (render_brief(record, language="en"), render_report(record)):
        assert "English" in text and "request.deliverable" in text


def test_completed_cli_get_and_artifacts_keep_reporting_and_output_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "Compare Argus evidence paths.", "deliverable": DELIVERABLE},
    )
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None)
    for command in ("get", "artifacts"):
        assert main([command, receipt["run_id"]], service=service) == 0
        response = json.loads(capsys.readouterr().out)
        assert "COMPLETED" in response["consumer_reporting_notice"]
        assert "Do not edit Argus" in response["consumer_reporting_notice"]
        assert "authorized" in response["consumer_reporting_notice"]
        assert response["output_contract"]["language"] == "en"
        assert response["output_contract"]["deliverable_satisfaction"] == "not_assessed"
    assert service.verify_run(receipt["run_id"])["valid"] is True


def test_legacy_spanish_run_is_not_relabelled_as_current_english_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_swarm.research_record as records

    original_build = records.build_research_record
    original_render = records.render_brief

    def legacy_record(*args, **kwargs):
        record = original_build(*args, **kwargs)
        record.pop("output_contract")
        record["limitations"] = [
            row for row in record["limitations"] if row["kind"] != "deliverable_contract"
        ]
        return record

    with monkeypatch.context() as legacy:
        legacy.setattr(records, "build_research_record", legacy_record)
        legacy.setattr(records, "render_brief", lambda record, **_: original_render(record, language="es"))
        receipt = _seal_receipt(
            tmp_path,
            request_body={
                "question": "Compare evidence paths.", "deliverable": DELIVERABLE,
                "preset": {"preset_id": "everyday-decision", "version": "1.0.3", "content_sha256": "a" * 64},
            },
        )
    archive = tmp_path / "runs" / receipt["run_id"]
    assert "## Decisión" in (archive / "final/brief.md").read_text(encoding="utf-8")
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None)
    for response in (service.get_research(receipt["run_id"]), service.list_artifacts(receipt["run_id"])):
        assert response["output_contract"]["language"] is None
        assert response["output_contract"]["kind"] == "not_recorded"
    assert service.verify_run(receipt["run_id"])["valid"] is True
