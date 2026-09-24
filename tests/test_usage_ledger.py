"""Issue #56 part C: usage ledger derived from sealed runs, never certified."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.mcp_server import create_server
from research_swarm.roster import build_roster, seal_roster_member
from research_swarm.service import ResearchService
from research_swarm.usage_ledger import ZERO_RUNS_NOTICE, empty_ledger
from tests.test_cli_mcp import FakeService, _schema_property_names, _tool_error_text
from tests.test_specialist_profiles import profile as make_profile


PRIMARY_ID = "ledger-56c-primary"
SIBLING_ID = "ledger-56c-sibling"
UNUSED_ID = "ledger-56c-unused"


def _service(
    root: Path,
    *,
    catalog: Catalog | None = None,
    client_id: str = "cursor",
    owner_id: str = "owner",
) -> ResearchService:
    store = catalog or Catalog(root)
    return ResearchService(
        root=root,
        owner_id=owner_id,
        client_id=client_id,
        catalog=store,
        launcher=lambda _run_id: None,
    )


def _register(service: ResearchService, profile_id: str) -> dict[str, Any]:
    snapshot = make_profile(profile_id=profile_id)
    return service.create_profile(snapshot)["profile"]


def _panel_roster(primary: Mapping[str, Any], sibling: Mapping[str, Any]) -> dict[str, Any]:
    members = [
        seal_roster_member(
            member_id="primary",
            profile=primary,
            focus="per-run focus for the primary lens",
            mission=str(primary["mission"]),
            starter_queries=["primary query"],
        ),
        seal_roster_member(
            member_id="sibling",
            profile=sibling,
            focus="per-run focus for the sibling lens",
            mission=str(sibling["mission"]),
            starter_queries=["sibling query"],
        ),
    ]
    return build_roster(
        roster_id="ledger-56c-panel",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "ledger-test"},
        members=members,
        selection_reason="Synthetic sealed panel for the usage ledger.",
        panel_non_substitutability_reason="Two distinct methods, not interchangeable.",
    )


def _single_roster(primary: Mapping[str, Any]) -> dict[str, Any]:
    members = [
        seal_roster_member(
            member_id="primary",
            profile=primary,
            focus="per-run focus for the empty participation",
            mission=str(primary["mission"]),
            starter_queries=["empty query"],
        )
    ]
    return build_roster(
        roster_id="ledger-56c-single",
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "ledger-test"},
        members=members,
        selection_reason="Synthetic sealed single for the usage ledger.",
    )


def _source(url: str, branch_id: str, *, access: str = "retrieved") -> dict[str, Any]:
    return {
        "source_id": url,
        "url": url,
        "access_state": access,
        "branch_id": branch_id,
        "title": url,
    }


def _claim(claim_id: str, branch_id: str) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "text": claim_id,
        "owner_branch_id": branch_id,
        "source_id": "https://example.com/shared",
    }


def _plant_sealed_run(
    catalog: Catalog,
    *,
    roster: Mapping[str, Any],
    owner_id: str,
    client_id: str,
    visibility: str = "shared",
    sources: list[dict[str, Any]] | None = None,
    claims: list[dict[str, Any]] | None = None,
    synthesis_claim_ids: list[str] | None = None,
    initial_phase_empty: dict[str, int] | None = None,
) -> str:
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": visibility},
        owner_id=owner_id,
        client_id=client_id,
        roster=dict(roster),
    )
    archive = catalog.archive(run.run_id)
    sources = list(sources or [])
    claims = list(claims or [])
    kept = list(synthesis_claim_ids or [])
    synthesis = None
    if kept:
        synthesis = {
            "claims": [
                {
                    "claim_id": claim_id,
                    "disposition": "adopt",
                    "statement": claim_id,
                    "evidence_ids": [],
                }
                for claim_id in kept
            ]
        }
    archive.write_atomic(
        "final/research-record.v1.json",
        {
            "schema_version": "research-record.v1",
            "run_id": run.run_id,
            "state": "COMPLETED",
            "claims": claims,
            "sources": sources,
            "synthesis": synthesis,
        },
    )
    ipe = {
        key: value
        for key, value in (initial_phase_empty or {}).items()
        if isinstance(value, int) and value > 0
    }
    archive.write_atomic(
        "final/run-receipt.v1.json",
        {
            "schema_version": "run-receipt.v1",
            "run_id": run.run_id,
            "state": "COMPLETED",
            "initial_phase_empty_by_profile_id": ipe,
            "contract_emitted": bool(kept),
        },
    )
    catalog.complete_run(
        run.run_id,
        {
            "run_id": run.run_id,
            "state": "COMPLETED",
            "sources": sources,
            "claims": claims,
            "attempts": [],
            "attempt_outputs": {},
        },
        owner_id=owner_id,
        client_id=client_id,
    )
    return run.run_id


def _plant_standard_pair(service: ResearchService) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    primary = _register(service, PRIMARY_ID)
    sibling = _register(service, SIBLING_ID)
    unused = _register(service, UNUSED_ID)
    branch_p = "branch:roster:primary"
    branch_s = "branch:roster:sibling"
    claims = [_claim(f"c{index}", branch_p) for index in range(1, 6)]
    _plant_sealed_run(
        service.catalog,
        roster=_panel_roster(primary, sibling),
        owner_id=service.owner_id,
        client_id=service.client_id,
        sources=[
            _source("https://example.com/exclusive-a", branch_p),
            _source("https://example.com/exclusive-b", branch_p),
            _source("https://example.com/shared", branch_p),
            _source("https://example.com/shared", branch_s),
            _source("https://example.com/sibling-only", branch_s),
        ],
        claims=claims,
        synthesis_claim_ids=["c1", "c2"],
    )
    _plant_sealed_run(
        service.catalog,
        roster=_single_roster(primary),
        owner_id=service.owner_id,
        client_id=service.client_id,
        sources=[],
        claims=[],
        synthesis_claim_ids=[],
    )
    return primary, sibling, unused


def test_usage_ledger_counts_two_sealed_runs_and_zeros_without_runs(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    service = _service(root)
    _plant_standard_pair(service)

    ledger = service.get_profile(PRIMARY_ID)["usage_ledger"]
    assert ledger["participations"] == 2
    assert ledger["sources_retrieved"] == 3
    assert ledger["exclusive_sources"] == 2
    assert ledger["claims_emitted"] == 5
    assert ledger["claims_kept_by_synthesis"] == 2
    assert ledger["sources_inaccessible"] == 0
    assert ledger["initial_phase_empty"] == 0
    assert ledger["last_used_at"]
    panel = ledger["by_topology"]["PANEL"]
    single = ledger["by_topology"]["SINGLE"]
    assert panel["participations"] == 1
    assert panel["sources_retrieved"] == 3
    assert panel["exclusive_sources"] == 2
    assert panel["claims_emitted"] == 5
    assert panel["claims_kept_by_synthesis"] == 2
    assert single["participations"] == 1
    assert single["sources_retrieved"] == 0
    assert single["claims_emitted"] == 0
    origin = ledger["by_lens_origin"]["registry"]
    assert origin["participations"] == 2
    assert origin["claims_kept_by_synthesis"] == 2

    unused = service.get_profile(UNUSED_ID)["usage_ledger"]
    assert unused == empty_ledger()
    assert unused["participations"] == 0
    assert unused["last_used_at"] is None

    listed = {
        item["profile_id"]: item
        for item in service.list_profiles()["profiles"]
        if item["profile_id"] in {PRIMARY_ID, UNUSED_ID}
    }
    summary = listed[PRIMARY_ID]["usage_ledger_summary"]
    assert summary["participations"] == 2
    assert summary["claims_kept_by_synthesis"] == 2
    assert summary["initial_phase_empty"] == 0
    assert summary["last_used_at"] == ledger["last_used_at"]
    unused_summary = listed[UNUSED_ID]["usage_ledger_summary"]
    assert unused_summary["participations"] == 0
    assert unused_summary["claims_kept_by_synthesis"] == 0
    assert unused_summary["last_used_at"] is None


def test_usage_ledger_ignores_private_runs_of_another_client(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    catalog = Catalog(root)
    cursor = _service(root, catalog=catalog, client_id="cursor")
    codex = _service(root, catalog=catalog, client_id="codex")
    primary = _register(cursor, PRIMARY_ID)
    sibling = _register(cursor, SIBLING_ID)
    _plant_sealed_run(
        catalog,
        roster=_panel_roster(primary, sibling),
        owner_id="owner",
        client_id="cursor",
        visibility="private",
        sources=[_source("https://example.com/private-only", "branch:roster:primary")],
        claims=[_claim("private-c1", "branch:roster:primary")],
        synthesis_claim_ids=["private-c1"],
    )
    assert cursor.get_profile(PRIMARY_ID)["usage_ledger"]["participations"] == 1
    assert cursor.get_profile(PRIMARY_ID)["usage_ledger"]["claims_kept_by_synthesis"] == 1
    foreign = codex.get_profile(PRIMARY_ID)["usage_ledger"]
    assert foreign["participations"] == 0
    assert foreign["claims_kept_by_synthesis"] == 0
    assert foreign == empty_ledger()


def test_resolve_roster_seals_usage_at_selection_and_warns_when_empty(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    service = _service(root)
    primary, sibling, unused = _plant_standard_pair(service)
    resolved = service.resolve_roster(
        selecting_client={"client_kind": "CLI", "client_name": "ledger-test"},
        selection_reason="Select after sealed history exists.",
        members=[
            {
                "member_id": "primary",
                "profile_id": primary["profile_id"],
                "profile_version": primary["version"],
                "profile_content_sha256": primary["content_sha256"],
                "mission": primary["mission"],
                "focus": "fresh focus for the used lens",
                "starter_queries": ["q"],
            },
            {
                "member_id": "unused",
                "profile_id": unused["profile_id"],
                "profile_version": unused["version"],
                "profile_content_sha256": unused["content_sha256"],
                "mission": unused["mission"],
                "focus": "fresh focus for the unused lens",
                "starter_queries": ["q"],
            },
        ],
        panel_non_substitutability_reason="Used versus unused lens.",
    )
    by_id = {item["member_id"]: item for item in resolved["roster"]["members"]}
    used_sel = by_id["primary"]["usage_at_selection"]
    assert used_sel["participations"] == 2
    assert used_sel["claims_kept_by_synthesis"] == 2
    assert "notice" not in used_sel
    unused_sel = by_id["unused"]["usage_at_selection"]
    assert unused_sel["participations"] == 0
    assert unused_sel["last_used_at"] is None
    assert unused_sel["notice"] == ZERO_RUNS_NOTICE
    usage = {item["member_id"]: item for item in resolved["member_usage"]}
    assert usage["primary"]["sharpened"] is True
    assert usage["primary"]["usage_ledger_summary"]["participations"] == 2
    assert usage["unused"]["usage_ledger_summary"]["notice"] == ZERO_RUNS_NOTICE
    assert usage["unused"]["usage_ledger_summary"]["last_used_at"] is None
    assert sibling["profile_id"] == SIBLING_ID


def test_usage_ledger_cache_is_not_authoritative(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    service = _service(root)
    _plant_standard_pair(service)
    first = service.get_profile(PRIMARY_ID)["usage_ledger"]
    cache_dir = root / "usage-ledger-cache"
    assert cache_dir.is_dir()
    for path in cache_dir.glob("*.json"):
        path.unlink()
    second = service.get_profile(PRIMARY_ID)["usage_ledger"]
    assert second["participations"] == first["participations"] == 2
    assert second["exclusive_sources"] == first["exclusive_sources"] == 2
    assert second["claims_kept_by_synthesis"] == 2


def test_mcp_get_profile_schema_closes_usage_ledger() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    get_schema = by_name["get_profile"].output_schema
    names = _schema_property_names(get_schema, get_schema)
    assert "usage_ledger" in names
    for field in (
        "participations",
        "sources_retrieved",
        "sources_inaccessible",
        "exclusive_sources",
        "claims_emitted",
        "claims_kept_by_synthesis",
        "initial_phase_empty",
        "last_used_at",
        "by_topology",
        "by_lens_origin",
    ):
        assert field in names, field
    resolve_schema = by_name["resolve_roster"].output_schema
    resolve_names = _schema_property_names(resolve_schema, resolve_schema)
    assert "member_usage" in resolve_names
    assert "usage_ledger_summary" in resolve_names
    assert "sharpened" in resolve_names
    summary_required = _usage_ledger_summary_required(resolve_schema)
    assert "last_used_at" not in summary_required


def _usage_ledger_summary_required(schema: dict[str, Any] | None) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    defs = schema.get("$defs") or schema.get("defs") or {}
    for name, node in defs.items():
        if "UsageLedgerSummary" not in str(name):
            continue
        if isinstance(node, dict):
            return {str(item) for item in (node.get("required") or [])}
    return set()


def test_mcp_resolve_roster_unused_lens_emits_last_used_at_null(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path / "archive")
    unused = _register(service, UNUSED_ID)
    server = create_server(service=service, advanced=True)
    result = asyncio.run(
        server.call_tool(
            "resolve_roster",
            {
                "selecting_client": {
                    "client_kind": "CLI",
                    "client_name": "ledger-test",
                },
                "selection_reason": "Unused lens must remain selectable.",
                "members": [
                    {
                        "member_id": "unused",
                        "profile_id": unused["profile_id"],
                        "profile_version": unused["version"],
                        "profile_content_sha256": unused["content_sha256"],
                        "mission": unused["mission"],
                        "focus": "fresh focus for the unused lens",
                        "starter_queries": ["q"],
                    }
                ],
                "topology": "SINGLE",
            },
        )
    )
    assert result.is_error is False, _tool_error_text(result)
    payload = result.structured_content or {}
    usage = (payload.get("member_usage") or [None])[0]
    assert isinstance(usage, dict)
    summary = usage["usage_ledger_summary"]
    assert summary["participations"] == 0
    assert summary["last_used_at"] is None
    assert summary["notice"] == ZERO_RUNS_NOTICE
    assert usage.get("notice") == ZERO_RUNS_NOTICE
    sealed = ((payload.get("roster") or {}).get("members") or [None])[0]
    assert isinstance(sealed, dict)
    assert sealed["usage_at_selection"]["participations"] == 0
    assert sealed["usage_at_selection"]["last_used_at"] is None
    assert sealed["usage_at_selection"]["notice"] == ZERO_RUNS_NOTICE
