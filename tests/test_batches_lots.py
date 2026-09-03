"""BATCHES splits declared lots; PANEL still replicates; synthesis reasons."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Mapping

import pytest

from research_swarm.controller import ResearchController
from research_swarm.lots import BATCHES_SYNTHESIS_BRANCH_ID
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    ProviderError,
    ProviderInvocation,
    ScriptedProvider,
    TOOL_CONTRACT_ASSIGNED,
    TOOL_CONTRACT_NONE,
    require_assigned_fetches,
)
from research_swarm.roster import build_roster
from research_swarm.service import ResearchService, ServiceError
from tests.test_client_selected_controller import _member_from_snapshot, profile_sink
from tests.test_dynamic_controller import claim, output, source
from tests.test_specialist_profiles import profile as candidate_profile


def _batches_roster(*member_ids: str) -> tuple[dict[str, Any], dict[str, Any]]:
    tracer = candidate_profile(
        profile_id="fixture-batches-tracer",
        capability="DISCOVERY",
        state="CANDIDATE",
        required_inputs=[],
    )
    return build_roster(
        roster_id="offline-batches-lots",
        topology="BATCHES",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(tracer, member_id=item) for item in member_ids],
        selection_reason="Declared lots, one member per lot.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Fixture-only experimental acknowledgement.",
    ), tracer


def _single_roster() -> tuple[dict[str, Any], dict[str, Any]]:
    tracer = candidate_profile(
        profile_id="fixture-single-local-tracer",
        capability="DISCOVERY",
        state="CANDIDATE",
        required_inputs=[],
    )
    return build_roster(
        roster_id="offline-single-local",
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(tracer, member_id="principal")],
        selection_reason="One member, local files, empty seed_urls.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Fixture-only experimental acknowledgement.",
    ), tracer


def _panel_roster() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    librarian = candidate_profile(
        profile_id="fixture-lot-librarian",
        capability="DISCOVERY",
        state="CANDIDATE",
        required_inputs=[],
    )
    red_team = candidate_profile(
        profile_id="fixture-lot-red-team",
        capability="ADVERSARIAL_CHECK",
        state="CANDIDATE",
        required_inputs=[],
    )
    roster = build_roster(
        roster_id="offline-panel-lots",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Panel keeps the full corpus on every lens.",
        panel_non_substitutability_reason=(
            "Discovery and adversarial check are non-substitutable."
        ),
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Fixture-only experimental acknowledgement.",
    )
    return roster, librarian, red_team


def _lookup(snapshots: dict[tuple[str, str], dict[str, Any]]):
    def lookup(profile_id: str, version: str, content_sha256: str) -> dict[str, Any]:
        snapshot = snapshots[(profile_id, version)]
        assert snapshot["content_sha256"] == content_sha256
        return snapshot

    return lookup


def _document(source_id: str, text: str) -> dict[str, str]:
    encoded = text.encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return {
        "source_id": source_id,
        "source_sha256": digest,
        "content_sha256": digest,
        "captured_at": "2026-08-27T00:00:00Z",
        "media_type": "text/markdown",
        "content_utf8": text,
    }


def _bundle(files: list[tuple[str, str]]) -> dict[str, Any]:
    sources = []
    documents = []
    for index, (path, text) in enumerate(files, start=1):
        encoded = text.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        source_id = f"source:local:{index}:{digest[:20]}"
        sources.append(
            {
                "request_path": path,
                "source_id": source_id,
                "source_sha256": digest,
                "canonical_byte_count": len(encoded),
                "captured_at": "2026-08-27T00:00:00Z",
                "retained_artifact": {
                    "source_id": source_id,
                    "media_type": "text/markdown",
                    "raw_sha256": digest,
                    "canonical_sha256": digest,
                    "canonical_path": f"sources/local/canonical/{index}.txt",
                },
            }
        )
        documents.append(_document(source_id, text))
    return {
        "sources": sources,
        "documents": documents,
        "bundle_sha256": "b" * 64,
    }


def test_batches_without_lots_fails_at_intake_before_run(tmp_path: Path) -> None:
    one = tmp_path / "session-a.md"
    two = tmp_path / "session-b.md"
    one.write_text("session A", encoding="utf-8")
    two.write_text("session B", encoding="utf-8")
    roster, _tracer = _batches_roster("lot-a", "lot-b")
    launched: list[str] = []
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=launched.append,
    )

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            {
                "question": "Digest the corpus.",
                "deliverable": "A source-bound digest.",
                "mode": "BATCHES",
                "local_sources": [str(one), str(two)],
            },
            idempotency_key="batches-missing-lots",
            roster=roster,
        )

    assert failure.value.code == "LOTS_REQUIRED"
    assert launched == []
    assert service.list_runs()["runs"] == []


def test_lot_that_exceeds_worker_ceiling_is_named_not_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import research_swarm.local_sources as local_source_module

    monkeypatch.setattr(local_source_module, "MAX_LOCAL_SOURCE_BYTES", 32)
    monkeypatch.setattr(local_source_module, "MAX_LOCAL_SOURCE_TOTAL_BYTES", 32)
    small = tmp_path / "ok.md"
    left = tmp_path / "session.md"
    right = tmp_path / "session__subagents__agent-1.md"
    small.write_bytes(b"ok")
    left.write_bytes(b"x" * 20)
    right.write_bytes(b"y" * 20)
    roster, tracer = _batches_roster("fits", "too-big")
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
    )
    service.client_catalog.create_profile(tracer)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            {
                "question": "Digest the corpus.",
                "deliverable": "A source-bound digest.",
                "mode": "BATCHES",
                "local_sources": [str(small), str(left), str(right)],
                "lots": [
                    {"lot_id": "fits", "local_sources": [str(small)]},
                    {
                        "lot_id": "too-big",
                        "local_sources": [str(left), str(right)],
                    },
                ],
            },
            idempotency_key="lot-too-big",
            roster=roster,
        )

    assert failure.value.code == "LOT_EXCEEDS_WORKER_BUDGET"
    assert "too-big" in failure.value.message
    assert service.list_runs()["runs"] == []


def test_lot_of_many_small_files_is_rejected_at_intake_not_after_run_id(
    tmp_path: Path,
) -> None:
    """Issue #32: 438 files / 702 KiB content passed the byte cap, then grok 400.

    Wrapping (fences + known_sources JSON) is what blows the provider input
    budget. Intake must name that lot and create no run.
    """

    small = tmp_path / "fits.md"
    small.write_text("ok")
    many_dir = tmp_path / "many"
    many_dir.mkdir()
    many_paths = []
    for index in range(600):
        path = many_dir / f"n{index:04d}.md"
        path.write_text("x")
        many_paths.append(path)
    roster, tracer = _batches_roster("fits", "too-many")
    launched: list[str] = []
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=launched.append,
    )
    service.client_catalog.create_profile(tracer)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            {
                "question": "Digest the corpus.",
                "deliverable": "A source-bound digest.",
                "mode": "BATCHES",
                "local_sources": [str(small), *[str(path) for path in many_paths]],
                "lots": [
                    {"lot_id": "fits", "local_sources": [str(small)]},
                    {
                        "lot_id": "too-many",
                        "local_sources": [str(path) for path in many_paths],
                    },
                ],
            },
            idempotency_key="lot-too-many-files",
            roster=roster,
        )

    assert failure.value.code == "LOT_EXCEEDS_WORKER_BUDGET"
    assert "too-many" in failure.value.message
    assert "600" in failure.value.message
    assert "475424" in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []


def test_batches_workers_receive_disjoint_covering_lots() -> None:
    roster, tracer = _batches_roster("session-a", "session-b")
    files = [
        ("session-a.md", "Claude decided then delegated."),
        ("session-a__subagents__agent-1.md", "Subagent executed the edit."),
        ("session-b.md", "Other session, no subagents."),
        ("session-b-extra.md", "Same causal chain as session B."),
    ]
    bundle = _bundle(files)
    seen: dict[str, set[str]] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        ids = {str(item["source_id"]) for item in invocation.local_source_documents}
        seen[branch_id] = ids
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            assert invocation.tool_contract == TOOL_CONTRACT_NONE
            assert invocation.assigned_urls == ()
            assert invocation.local_source_documents == ()
            return output(
                claims=[
                    claim(
                        "synthesis",
                        None,
                        "Lots agree that delegation leaves an action trail.",
                        None,
                    )
                ]
            )
        assert invocation.tool_contract == TOOL_CONTRACT_NONE
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(
            sources=[
                source(
                    f"lead-{branch_id}",
                    "https://example.com/lot",
                    kind="material",
                    authority="primary_repository",
                    access_state="retrieved",
                )
            ],
            claims=[
                claim(
                    f"claim-{branch_id}",
                    f"lead-{branch_id}",
                    text,
                    text[:12],
                )
            ],
        )

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(tracer["profile_id"], tracer["version"]): tracer}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        {
            "question": "Digest the corpus.",
            "deliverable": "A source-bound digest.",
            "mode": "BATCHES",
            "local_sources": [path for path, _ in files],
            "lots": [
                {
                    "lot_id": "session-a",
                    "local_sources": [
                        "session-a.md",
                        "session-a__subagents__agent-1.md",
                    ],
                },
                {
                    "lot_id": "session-b",
                    "local_sources": ["session-b.md", "session-b-extra.md"],
                },
            ],
        },
        "run-batches-lots",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    lot_ids = {
        key: value
        for key, value in seen.items()
        if key != BATCHES_SYNTHESIS_BRANCH_ID
    }
    assert len(lot_ids) == 2
    all_docs = {item["source_id"] for item in bundle["documents"]}
    assigned = set().union(*lot_ids.values())
    assert assigned == all_docs
    overlap = set.intersection(*lot_ids.values())
    assert overlap == set()
    for docs in lot_ids.values():
        assert docs != all_docs
    assert BATCHES_SYNTHESIS_BRANCH_ID in seen
    assert any("delegation leaves an action trail" in row["text"] for row in result.claims)


def test_panel_still_replicates_the_full_corpus() -> None:
    roster, librarian, red_team = _panel_roster()
    files = [
        ("session-a.md", "chain A"),
        ("session-b.md", "chain B"),
    ]
    bundle = _bundle(files)
    seen: list[set[str]] = []

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        seen.append({str(item["source_id"]) for item in invocation.local_source_documents})
        return output(
            sources=[
                source(
                    f"lead-{invocation.branch['branch_id']}",
                    "https://example.com/panel",
                    kind="material",
                    authority="primary_repository",
                    access_state="retrieved",
                )
            ]
        )

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        {
            "question": "Verify the corpus.",
            "deliverable": "A source-bound verdict.",
            "mode": "PANEL",
            "local_sources": [path for path, _ in files],
        },
        "run-panel-replicate",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    all_docs = {item["source_id"] for item in bundle["documents"]}
    assert seen == [all_docs, all_docs]


def test_assigned_contract_rejects_unlisted_fetch() -> None:
    with pytest.raises(ProviderError) as failure:
        require_assigned_fetches(
            (
                {
                    "tool_name": "WebFetch",
                    "url": "https://evil.example/x",
                },
            ),
            assigned_urls=("https://ok.example/a",),
        )
    assert failure.value.code == "TRACE_ASSIGNED_URL_VIOLATION"
    assert "https://evil.example/x" in failure.value.message
    require_assigned_fetches(
        ({"tool_name": "WebFetch", "url": "https://ok.example/a"},),
        assigned_urls=("https://ok.example/a",),
    )


def test_lots_field_is_rejected_outside_batches() -> None:
    with pytest.raises(IntakeError) as failure:
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "mode": "PANEL",
                "lots": [{"lot_id": "a", "local_sources": []}],
            }
        )
    assert failure.value.code == "LOTS_ONLY_FOR_BATCHES"


def test_batches_synthesis_names_a_cross_lot_contradiction() -> None:
    roster, tracer = _batches_roster("lot-a", "lot-b")
    files = [("a.md", "A says keep."), ("b.md", "B says replace.")]
    bundle = _bundle(files)

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        if invocation.branch["branch_id"] == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[
                    claim(
                        "contradiction",
                        None,
                        "Lot A says keep; lot B says replace. Both stand.",
                        None,
                    )
                ]
            )
        label = "keep" if "lot-a" in invocation.branch["branch_id"] else "replace"
        return output(
            sources=[
                source(
                    f"src-{label}",
                    "https://example.com/" + label,
                    kind="material",
                    authority="primary_repository",
                    access_state="retrieved",
                )
            ],
            claims=[
                claim(
                    label,
                    f"src-{label}",
                    f"The lot concludes {label}.",
                    label,
                )
            ],
        )

    result = ResearchController(
        ScriptedProvider(worker),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(tracer["profile_id"], tracer["version"]): tracer}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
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
        "run-batches-contradiction",
        roster=roster,
        local_source_bundle=bundle,
    )

    texts = [row["text"] for row in result.claims]
    assert any("keep" in text and "replace" in text for text in texts)
    origins = {row.get("owner_branch_id") for row in result.claims}
    assert any(item and "lot-a" in item for item in origins)
    assert any(item and "lot-b" in item for item in origins)
    assert any(item == BATCHES_SYNTHESIS_BRANCH_ID for item in origins)


def _controller(provider: ScriptedProvider, tracer: dict[str, Any]) -> ResearchController:
    return ResearchController(
        provider,
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(tracer["profile_id"], tracer["version"]): tracer}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    )


def test_lot_without_seed_urls_runs_none_lot_with_urls_runs_assigned() -> None:
    roster, tracer = _batches_roster("local-only", "with-url")
    files = [("local.md", "Local chain only."), ("linked.md", "Chain plus a URL.")]
    bundle = _bundle(files)
    seed = "https://example.com/assigned-lot"
    seen: dict[str, str] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        seen[branch_id] = invocation.tool_contract
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            assert invocation.tool_contract == TOOL_CONTRACT_NONE
            assert invocation.assigned_urls == ()
            return output(
                claims=[
                    claim("synthesis", None, "Local-only and URL lots differ by reach.", None)
                ]
            )
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(
            claims=[claim(f"c-{branch_id}", None, text, text[:8])],
        )

    result = _controller(ScriptedProvider(worker), tracer).execute(
        {
            "question": "Digest.",
            "deliverable": "Digest.",
            "mode": "BATCHES",
            "local_sources": ["local.md", "linked.md"],
            "seed_urls": [seed],
            "lots": [
                {"lot_id": "local-only", "local_sources": ["local.md"]},
                {
                    "lot_id": "with-url",
                    "local_sources": ["linked.md"],
                    "seed_urls": [seed],
                },
            ],
        },
        "run-batches-none-vs-assigned",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen["branch:roster:local-only"] == TOOL_CONTRACT_NONE
    assert seen["branch:roster:with-url"] == TOOL_CONTRACT_ASSIGNED
    assert seen[BATCHES_SYNTHESIS_BRANCH_ID] == TOOL_CONTRACT_NONE
    url_invocations = [
        item
        for item in result.attempts
        if item.branch_id == "branch:roster:with-url"
    ]
    assert url_invocations


def test_single_local_sources_without_seed_urls_run_none() -> None:
    """Issue #33: SINGLE with files on disk and empty seed_urls is NONE, like BATCHES."""

    roster, tracer = _single_roster()
    files = [
        ("session.md", "The assigned session delegated then wrote the patch."),
        ("session__subagents__agent-1.md", "Subagent executed the edit."),
    ]
    bundle = _bundle(files)
    seen: dict[str, str] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        seen[branch_id] = invocation.tool_contract
        assert invocation.assigned_urls == ()
        assert invocation.local_source_documents
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(
            claims=[claim(f"c-{branch_id}", None, text, text[:12])],
        )

    result = _controller(ScriptedProvider(worker), tracer).execute(
        {
            "question": "Digest the assigned session.",
            "deliverable": "Digest.",
            "mode": "SINGLE",
            "local_sources": ["session.md", "session__subagents__agent-1.md"],
            "seed_urls": [],
        },
        "run-single-local-none",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert seen["branch:roster:principal"] == TOOL_CONTRACT_NONE
    assert any("delegated then wrote" in row["text"] for row in result.claims)


def test_assigned_docs_empty_plan_is_incomplete_then_retry_reads_the_lot() -> None:
    roster, tracer = _batches_roster("lot-a", "lot-b")
    files = [("a.md", "Session A delegated."), ("b.md", "Session B replaced.")]
    bundle = _bundle(files)
    calls: dict[str, int] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        calls[branch_id] = calls.get(branch_id, 0) + 1
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[
                    claim(
                        "synthesis",
                        None,
                        "A delegated; B replaced. Only synthesis sees both.",
                        None,
                    )
                ]
            )
        if calls[branch_id] == 1:
            assert invocation.incomplete_retry is False
            return output(
                claims=[],
                sources=[],
                gaps=[],
                stop_reason="Starting local-source analysis",
            )
        assert invocation.incomplete_retry is True
        assert invocation.tool_contract == TOOL_CONTRACT_NONE
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(claims=[claim(f"c-{branch_id}", None, text, text[:8])])

    result = _controller(ScriptedProvider(worker), tracer).execute(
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
        "run-batches-empty-then-read",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert calls["branch:roster:lot-a"] == 2
    assert calls["branch:roster:lot-b"] == 2
    assert any("Session A delegated" in row["text"] for row in result.claims)
    assert any("Session B replaced" in row["text"] for row in result.claims)
    assert any("only synthesis sees both" in row["text"].casefold() for row in result.claims)


def test_assigned_docs_honest_gap_is_a_finished_lot() -> None:
    roster, tracer = _batches_roster("lot-a", "lot-b")
    files = [("a.md", "opaque"), ("b.md", "also opaque")]
    bundle = _bundle(files)

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        if invocation.branch["branch_id"] == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[claim("synthesis", None, "Both lots named the same gap.", None)]
            )
        return output(
            claims=[],
            gaps=[
                {
                    "gap_id": "unread-bytes",
                    "claim_id": None,
                    "source_ids": [],
                    "cause": "The assigned document is present but does not resolve the question.",
                    "exact_action": "The next run should bring a complementary source.",
                    "decision_change": "Without that source the lot stays unresolved.",
                    "actionable": False,
                }
            ],
        )

    result = _controller(ScriptedProvider(worker), tracer).execute(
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
        "run-batches-honest-gap",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    lot_attempts = [
        item
        for item in result.attempts
        if item.branch_id not in {BATCHES_SYNTHESIS_BRANCH_ID, "branch:roster-root"}
        and item.status == "COMPLETED"
    ]
    assert len(lot_attempts) == 2


def test_one_lot_tool_policy_violation_preserves_siblings_and_synthesis() -> None:
    roster, tracer = _batches_roster("lot-a", "lot-b")
    files = [("a.md", "A kept the design."), ("b.md", "B tried an out-of-scope MCP call.")]
    bundle = _bundle(files)
    synthesis_failed: list[Mapping[str, Any]] = []

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        if branch_id == "branch:roster:lot-b":
            raise ProviderError(
                "TRACE_TOOL_POLICY_VIOLATION",
                "trace contains a blocked paper-search-mcp or MCP tool call",
            )
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            synthesis_failed.extend(list(invocation.failed_branches))
            return output(
                claims=[
                    claim(
                        "synthesis",
                        None,
                        "Lot A kept the design; lot B produced no claims after a tool-policy violation.",
                        None,
                    )
                ]
            )
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(claims=[claim("kept", None, text, "kept")])

    result = _controller(ScriptedProvider(worker), tracer).execute(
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
        "run-batches-one-lot-violation",
        roster=roster,
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    assert result.state != "FAILED"
    assert any(row["code"] == "TRACE_TOOL_POLICY_VIOLATION" for row in result.failed_branches)
    assert any("A kept the design" in row["text"] for row in result.claims)
    assert any("lot B produced no claims" in row["text"] for row in result.claims)
    assert any("branch:roster:lot-b" in str(row.get("branch_id")) for row in synthesis_failed)
    assert any("BATCHES lot" in warning for warning in result.warnings)


def _binding_artifacts(
    *,
    run_id: str,
    attempt_id: str,
    session_id: str,
    tool_contract: str,
    allowed_tools: list[str],
    frozen_corpus_sha256: str | None = None,
    frozen_corpus_payload_sha256: str | None = None,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    authorization = {
        "allowed_tools": allowed_tools,
        "attempt_id": attempt_id,
        "authorization_grant_path": None,
        "authorization_grant_sha256": None,
        "authorization_sha256": None,
        "authorization_state": "local_operator_login",
        "campaign_id": None,
        "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
        "frozen_corpus_sha256": frozen_corpus_sha256,
        "requested_model": "grok-4.6",
        "run_id": run_id,
        "session_id": session_id,
        "stage_id": None,
        "tool_contract": tool_contract,
    }
    session_binding = {
        "attempt_id": attempt_id,
        "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
        "frozen_corpus_sha256": frozen_corpus_sha256,
        "resume": False,
        "run_id": run_id,
        "session_id": session_id,
        "tool_contract": tool_contract,
    }
    receipt = {
        "attempt_id": attempt_id,
        "authorization_grant_sha256": None,
        "authorization_sha256": None,
        "campaign_id": None,
        "campaign_stage_id": None,
        "expected_backend_model": "grok-4.6-build",
        "frozen_corpus_payload_sha256": frozen_corpus_payload_sha256,
        "frozen_corpus_sha256": frozen_corpus_sha256,
        "observed_backend_model": "grok-4.6-build",
        "requested_model": "grok-4.6",
        "resolved_model": "grok-4.6",
        "session_id": session_id,
        "tool_contract": tool_contract,
    }
    artifacts = {
        "authorization": json.dumps(authorization, sort_keys=True).encode(),
        "session_binding": json.dumps(session_binding, sort_keys=True).encode(),
    }
    return receipt, artifacts


def test_operational_none_and_assigned_receipts_index_without_frozen_hashes() -> None:
    session_id = str(uuid.uuid4())
    none_receipt, none_artifacts = _binding_artifacts(
        run_id="run-none",
        attempt_id="attempt:branch:roster:m1:1",
        session_id=session_id,
        tool_contract=TOOL_CONTRACT_NONE,
        allowed_tools=[],
    )
    ResearchService._validate_grok_attempt_bindings(
        "run-none", none_receipt, none_artifacts
    )
    assigned_receipt, assigned_artifacts = _binding_artifacts(
        run_id="run-assigned",
        attempt_id="attempt:branch:roster:m2:1",
        session_id=session_id,
        tool_contract=TOOL_CONTRACT_ASSIGNED,
        allowed_tools=["WebFetch"],
    )
    ResearchService._validate_grok_attempt_bindings(
        "run-assigned", assigned_receipt, assigned_artifacts
    )


def test_none_receipt_with_only_one_frozen_hash_still_fails_closed() -> None:
    session_id = str(uuid.uuid4())
    receipt, artifacts = _binding_artifacts(
        run_id="run-mixed-none",
        attempt_id="attempt:branch:roster:m1:1",
        session_id=session_id,
        tool_contract=TOOL_CONTRACT_NONE,
        allowed_tools=[],
        frozen_corpus_sha256="a" * 64,
        frozen_corpus_payload_sha256=None,
    )
    with pytest.raises(ServiceError) as failure:
        ResearchService._validate_grok_attempt_bindings(
            "run-mixed-none", receipt, artifacts
        )
    assert failure.value.code == "PROVIDER_ARTIFACT_BINDING_MISMATCH"
