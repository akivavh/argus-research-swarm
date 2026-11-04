"""Issue #163 PR A: team-preset.v1 catalog, everyday-decision, intake expansion."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.client_catalog import ClientCatalog, ClientCatalogError
from research_swarm.mcp_server import create_server
from research_swarm.service import ResearchService
from research_swarm.team_presets import (
    TEAM_PRESET_SCHEMA,
    preset_content_sha256,
    validate_team_preset,
)
from tests.test_cli_mcp import FakeService

_FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "issue163_pilot_shape.json").read_text(
        encoding="utf-8"
    )
)
_EVERYDAY = "everyday-decision"


def _service(tmp_path: Path) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def _unsigned_preset(
    *,
    preset_id: str = "temp-preset",
    version: str = "1.0.0",
    members: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    rows = members or [
        {
            "member_id": "a",
            "profile_id": "p-a",
            "profile_version": "1.0.0",
            "profile_content_sha256": "a" * 64,
            "capability": "PRIMARY_DOC_ANALYSIS",
            "mission": "Constraints.",
            "focus": "Primary docs.",
            "starter_queries": ["constraints datasheet"],
        },
        {
            "member_id": "b",
            "profile_id": "p-b",
            "profile_version": "1.0.0",
            "profile_content_sha256": "b" * 64,
            "capability": "QUANTITATIVE_ANALYSIS",
            "mission": "Prices.",
            "focus": "Live offers.",
            "starter_queries": ["live price shop"],
        },
    ]
    return {
        "schema_version": TEAM_PRESET_SCHEMA,
        "preset_id": preset_id,
        "version": version,
        "topology": "PANEL",
        "members": rows,
        "non_substitutability_reason": "Two distinct methods.",
        "request_skeleton": {
            "deliverable": "A short decision brief with sourced figures.",
            "constraints": [
                "Every price must carry shop, URL and observation date.",
            ],
            "usage_budget": {"max_total_tokens": 10_000_000},
            "mode": "PANEL",
        },
        "owner_inputs": [
            {
                "key": "budget",
                "prompt": "Hard budget?",
                "required": True,
                "per_case_instruction": "Answer per budget band and name the missing ceiling as a gap.",
            }
        ],
        "language": "es",
    }


def _valid_preset(**kwargs: Any) -> dict[str, Any]:
    unsigned = _unsigned_preset(**kwargs)
    unsigned["content_sha256"] = preset_content_sha256(unsigned)
    return unsigned


def test_validate_team_preset_rejects_digest_mismatch() -> None:
    payload = _valid_preset()
    payload["content_sha256"] = ("0" if payload["content_sha256"][0] != "0" else "1") + payload[
        "content_sha256"
    ][1:]
    with pytest.raises(Exception, match="content_sha256 mismatch"):
        validate_team_preset(payload)


def test_create_preset_stores_and_get_roundtrip(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    created = catalog.create_preset(_valid_preset())["preset"]
    fetched = catalog.get_preset(created["preset_id"])["preset"]
    assert fetched == created
    assert fetched["schema_version"] == TEAM_PRESET_SCHEMA


def test_corrupt_preset_is_invalid_not_missing(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    preset = _valid_preset()
    catalog.create_preset(preset)
    path = catalog.presets_dir / f"{preset['preset_id']}__{preset['version']}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    digest = str(payload["content_sha256"])
    payload["content_sha256"] = ("0" if digest[0] != "0" else "1") + digest[1:]
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ClientCatalogError, match="PRESET_INVALID") as fetched:
        catalog.get_preset(preset["preset_id"])
    assert fetched.value.code == "PRESET_INVALID"
    listed = catalog.list_presets()
    dropped_ids = {row["id"] for row in listed["dropped"]}
    assert preset["preset_id"] in dropped_ids


def test_adapt_preset_bumps_version(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    catalog.create_preset(_valid_preset(version="1.0.0"))
    adapted = catalog.adapt_preset(
        "temp-preset",
        adaptations={"language": "en"},
    )["preset"]
    assert adapted["version"] == "1.0.1"
    assert adapted["language"] == "en"
    assert adapted["content_sha256"] == preset_content_sha256(adapted)


def test_everyday_decision_is_shipped_and_pinned() -> None:
    catalog = ClientCatalog(Path("unused-archive-does-not-need-to-exist"))
    listed = catalog.list_presets()
    ids = [row["preset_id"] for row in listed["presets"]]
    assert _EVERYDAY in ids
    fetched = catalog.get_preset(_EVERYDAY)
    preset = fetched["preset"]
    assert fetched["source"] in {"shipped", "registry"}
    assert preset["preset_id"] == _EVERYDAY
    assert preset["schema_version"] == TEAM_PRESET_SCHEMA
    assert preset["content_sha256"] == preset_content_sha256(preset)
    blob = json.dumps(preset, ensure_ascii=False).lower()
    for needle in _FIXTURE["forbidden_in_preset"]:
        assert needle.lower() not in blob


def test_everyday_decision_matches_pilot_shape() -> None:
    catalog = ClientCatalog(Path("unused-archive-does-not-need-to-exist"))
    preset = catalog.get_preset(_EVERYDAY)["preset"]
    assert preset["topology"] == _FIXTURE["topology"]
    assert len(preset["members"]) == _FIXTURE["member_count"]
    assert [row["member_id"] for row in preset["members"]] == _FIXTURE["member_ids"]
    assert [row["capability"] for row in preset["members"]] == _FIXTURE["capabilities"]
    budget = preset["request_skeleton"]["usage_budget"]["max_total_tokens"]
    assert budget == _FIXTURE["usage_budget_max_total_tokens"]
    policy = preset["request_skeleton"].get("tool_policy") or {}
    denied = {str(item) for item in policy.get("deny") or []}
    assert ("XSearch" in denied) is _FIXTURE["xsearch_denied"]
    assert preset["language"] == _FIXTURE["language"]
    constraints = " ".join(preset["request_skeleton"]["constraints"])
    for needle in _FIXTURE["constraint_needles"]:
        assert needle in constraints
    keys = [row["key"] for row in preset["owner_inputs"]]
    assert keys == ["budget", "location", "constraints", "as_of"]
    for row in preset["owner_inputs"]:
        assert row["required"] is True
        assert row["prompt"].strip()
        assert row["per_case_instruction"].strip()


def test_expand_preset_matches_pilot_roster_and_request_shape(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    expanded = catalog.expand_preset(
        _EVERYDAY,
        question="Which option should the owner pick under a hard budget?",
        owner_inputs={
            "budget": "50 EUR",
            "location": "Germany",
            "constraints": "Standard format",
            "as_of": "2026-09-06",
        },
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
    )
    roster = expanded["roster"]
    request = expanded["request"]
    assert roster["schema_version"] == "roster.v2"
    assert roster["topology"] == "PANEL"
    assert len(roster["members"]) == 4
    assert [row["member_id"] for row in roster["members"]] == _FIXTURE["member_ids"]
    assert request["mode"] == "PANEL"
    assert request["usage_budget"]["max_total_tokens"] == 10_000_000
    assert request["schema_version"] == "research-request.v1.2"
    assert request["preset"]["preset_id"] == _EVERYDAY
    assert request["preset"]["version"]
    assert request["preset"]["content_sha256"] == catalog.get_preset(_EVERYDAY)["preset"]["content_sha256"]
    policy = request.get("tool_policy") or {}
    assert "XSearch" not in {str(item) for item in policy.get("deny") or []}
    statements = [row["statement"] for row in request["owner_context"]]
    assert any("50 EUR" in item for item in statements)
    assert all(row["provenance"] == "owner_stated" for row in request["owner_context"])
    constraints = " ".join(request["constraints"])
    for needle in _FIXTURE["constraint_needles"]:
        assert needle in constraints
    question = "Which option should the owner pick under a hard budget?"
    for member in roster["members"]:
        joined = " ".join(member["starter_queries"])
        assert "hard budget" in joined
        assert "recent user reports" in joined
        assert member["starter_queries"][0]  # preset seeds kept, question seeds appended


def test_expand_per_case_adds_gap_constraints(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    expanded = catalog.expand_preset(
        _EVERYDAY,
        question="Which option?",
        owner_inputs={"budget": "50 EUR"},
        per_case=True,
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
    )
    joined = " ".join(expanded["request"]["constraints"])
    assert "location" in joined.lower() or "market" in joined.lower()
    assert "gap" in joined.lower()
    statements = [row["statement"] for row in expanded["request"]["owner_context"]]
    assert any("50 EUR" in item for item in statements)


def test_start_research_preset_seals_identity(tmp_path: Path) -> None:
    service = _service(tmp_path)
    started = service.start_research(
        {"question": "Which option should the owner pick?"},
        idempotency_key="preset-start-1",
        preset=_EVERYDAY,
        owner_inputs={
            "budget": "50 EUR",
            "location": "Germany",
            "constraints": "Standard",
            "as_of": "2026-09-06",
        },
    )
    archive = service.catalog.archive(started["run_id"])
    sealed = json.loads((archive.path / "request.v1.json").read_text(encoding="utf-8"))
    roster = json.loads((archive.path / "roster.v1.json").read_text(encoding="utf-8"))
    assert sealed["preset"]["preset_id"] == _EVERYDAY
    assert sealed["preset"]["content_sha256"]
    assert sealed["schema_version"] == "research-request.v1.3"
    assert roster["topology"] == "PANEL"
    assert len(roster["members"]) == 4


def test_capabilities_advertises_team_presets(tmp_path: Path) -> None:
    caps = _service(tmp_path).capabilities()
    advertised = caps["team_presets"]
    assert _EVERYDAY in advertised["ids"]
    assert advertised["schema_version"] == TEAM_PRESET_SCHEMA


def test_cli_presets_list_and_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    service = _service(tmp_path)
    assert main(["--root", str(tmp_path / "archive"), "presets", "list"], service=service) == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(row["preset_id"] == _EVERYDAY for row in listed["presets"])
    assert main(
        ["--root", str(tmp_path / "archive"), "presets", "show", _EVERYDAY],
        service=service,
    ) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["preset"]["preset_id"] == _EVERYDAY


def test_cli_start_preset_forwards(capsys: pytest.CaptureFixture[str]) -> None:
    service = FakeService()
    code = main(
        [
            "start",
            "--preset",
            _EVERYDAY,
            "--question",
            "Which option?",
            "--owner-input",
            "budget=50 EUR",
            "--idempotency-key",
            "k-preset",
        ],
        service=service,  # type: ignore[arg-type]
    )
    assert code == 0
    capsys.readouterr()
    name, (request,), kwargs = service.calls[0]
    assert name == "start_research"
    assert request["question"] == "Which option?"
    assert kwargs["preset"] == _EVERYDAY
    assert kwargs["owner_inputs"]["budget"] == "50 EUR"
    assert kwargs["roster"] is None


def test_cli_estimate_accepts_preset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "archive"
    root.mkdir()
    code = main(
        [
            "--root",
            str(root),
            "estimate",
            "--preset",
            _EVERYDAY,
            "--question",
            "Which option under 50 EUR in Germany?",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code in {0, 2}
    assert payload.get("member_count") == 4 or payload.get("error")
    if "error" not in payload:
        assert "projected_total" in payload


def test_missing_owner_inputs_park_before_any_provider(tmp_path: Path) -> None:
    launches: list[str] = []
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(tmp_path / "archive"),
        launcher=launches.append,
    )
    started = service.start_research(
        {"question": "Which option should the owner pick?"},
        idempotency_key="park-owner-1",
        preset=_EVERYDAY,
    )
    assert started["state"] == "WAITING_FOR_INPUT"
    assert launches == []
    pending = started.get("input_required") or []
    assert len(pending) == 4
    assert {row["kind"] for row in pending} == {"OWNER_INPUT"}
    keys = {str(row["followup_id"]).rsplit(":", 1)[-1] for row in pending}
    assert keys == {"budget", "location", "constraints", "as_of"}

    answers = {
        "budget": "50 EUR",
        "location": "Germany",
        "constraints": "Standard",
        "as_of": "2026-09-06",
    }
    for row in pending:
        key = str(row["followup_id"]).rsplit(":", 1)[-1]
        bound = service.provide_research_input(
            started["run_id"],
            {"request_id": row["request_id"], "response": {"answer": answers[key]}},
            idempotency_key=f"bind-{key}",
        )
        assert bound["input"]["kind"] == "OWNER_INPUT"
    paused = service.get_research(started["run_id"])
    assert paused["state"] == "PAUSED"
    resumed = service.resume_research(started["run_id"], idempotency_key="resume-owner-1")
    assert launches == [started["run_id"]]
    archive = service.catalog.archive(started["run_id"])
    sealed_request = json.loads((archive.path / "request.v1.json").read_text(encoding="utf-8"))
    statements = [row["statement"] for row in sealed_request.get("owner_context") or []]
    assert any("50 EUR" in item for item in statements)
    assert any("Germany" in item for item in statements)
    assert resumed["run_id"] == started["run_id"]


def test_per_case_does_not_park_for_missing_owner_inputs(tmp_path: Path) -> None:
    launches: list[str] = []
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(tmp_path / "archive"),
        launcher=launches.append,
    )
    started = service.start_research(
        {"question": "Which option?"},
        idempotency_key="per-case-no-park",
        preset=_EVERYDAY,
        per_case=True,
    )
    assert started["state"] != "WAITING_FOR_INPUT"
    assert launches == [started["run_id"]]


def test_brief_renders_from_fixture_contract() -> None:
    from research_swarm.research_record import render_brief

    record = {
        "state": "COMPLETED",
        "contract_emitted": True,
        "request": {
            "question": "Which option?",
            "preset": {
                "preset_id": "everyday-decision",
                "version": "1.0.3",
                "content_sha256": "a" * 64,
            },
        },
        "synthesis": {
            "recommendation": {
                "decision": "CONDITIONAL_YES",
                "summary": "Pick option A at 40 EUR if compatibility holds.",
            },
            "confidence": 0.4,
        },
        "claims": [
            {
                "claim_id": "c-price",
                "text": "Option A lists at 40 EUR at Shop X.",
                "source_id": "src-1",
            },
            {
                "claim_id": "c-cheap",
                "text": "Option B is the cheaper alternative at 12 EUR.",
                "source_id": "src-2",
            },
        ],
        "sources": [
            {
                "source_id": "src-1",
                "url": "https://shop.example/a",
                "observed_at": "2026-09-06",
                "origin": "web",
                "access_state": "retrieved",
            },
            {
                "source_id": "src-2",
                "url": "https://shop.example/b",
                "observed_at": "2026-09-06",
                "origin": "web",
                "access_state": "retrieved",
            },
        ],
        "epistemic": {
            "c-price": "adopt",
            "c-cheap": "followup_required",
        },
        "followups": [
            {
                "followup_id": "fu-1",
                "state": "requested",
                "exact_action": "Confirm live stock at Shop X before buying.",
            }
        ],
        "limitations": [{"kind": "claim_gap", "text": "No independent lab test found."}],
    }
    brief = render_brief(record, language="es")
    lower = brief.lower()
    assert "derivaci" in lower or "derivado" in lower or "derivaci\u00f3n" in brief
    assert "contrato" in lower
    assert "Decisi" in brief or "Decisión" in brief
    assert "40 EUR" in brief
    assert "12 EUR" in brief
    assert "comprobar antes de decidir" in lower
    assert "Confirm live stock" in brief
    assert "https://shop.example/a" in brief
    assert "2026-09-06" in brief
    assert "No independent lab test found" in brief
    assert "fallo" not in lower


def test_completed_preset_run_writes_brief(tmp_path: Path) -> None:
    from tests.test_tool_policy_source_origin import _seal_receipt

    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "Which option?",
            "deliverable": "Spanish decision brief.",
            "preset": {
                "preset_id": "everyday-decision",
                "version": "1.0.3",
                "content_sha256": "a" * 64,
            },
        },
        result_extra={
            "claims": [
                {
                    "claim_id": "c1",
                    "text": "The cheap option costs 12 EUR.",
                    "source_id": "src-1",
                }
            ],
            "sources": [
                {
                    "source_id": "src-1",
                    "url": "https://shop.example/cheap",
                    "observed_at": "2026-09-06",
                    "origin": "web",
                    "access_state": "retrieved",
                }
            ],
            "ledger_revisions": [
                {"claim_id": "c1", "disposition": "adopt"}
            ],
            "followups": [
                {
                    "followup_id": "fu-1",
                    "state": "requested",
                    "exact_action": "Check the live listing date.",
                }
            ],
        },
        idempotency_key="brief-preset-1",
    )
    archive = Path(tmp_path) / "runs" / receipt["run_id"]
    brief_path = archive / "final" / "brief.md"
    assert brief_path.is_file()
    text = brief_path.read_text(encoding="utf-8")
    assert "contract" in text.lower()
    assert "12 EUR" in text
    assert "what to check before deciding" in text.lower()


def test_mcp_lists_preset_tools() -> None:
    import asyncio

    server = create_server(service=FakeService())  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert "list_presets" in names
    assert "get_preset" in names
    start = {tool.name: tool for tool in tools}["start_research"]
    properties = start.input_schema["properties"]
    assert "preset" in properties
