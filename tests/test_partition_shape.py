"""Issue #11: BATCHES workers get partition shape, not a sibling coverage map.

Bound to run rs_01M13HHHCP8SVGVG9PSTYZEHK3. Workers must not treat sibling
lots as missing-from-the-world, and must not receive a writable sibling map.
"""

from __future__ import annotations

import json
import uuid

from research_swarm.lots import (
    BATCHES_SYNTHESIS_BRANCH_ID,
    PARTITION_SHAPE_OVERLAY_LINES,
    build_partition_shape,
)
from research_swarm.provider import ProviderInvocation, TOOL_CONTRACT_NONE, _build_prompt
from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from tests.test_batches_lots import _batches_roster, _bundle, _lookup
from tests.test_client_selected_controller import profile_sink
from tests.test_dynamic_controller import claim, output


def test_partition_shape_is_declared_order_not_completion_order() -> None:
    lots = [
        {"lot_id": "session-b", "local_sources": ["b.md"]},
        {"lot_id": "session-a", "local_sources": ["a.md"]},
    ]
    first = build_partition_shape(
        lot=lots[0],
        lots=lots,
        assigned_source_count=1,
        run_source_count=2,
    )
    second = build_partition_shape(
        lot=lots[1],
        lots=lots,
        assigned_source_count=1,
        run_source_count=2,
    )
    assert first == {
        "lot_id": "session-b",
        "lot_index": 1,
        "lot_count": 2,
        "assigned_source_count": 1,
        "run_source_count": 2,
    }
    assert second["lot_index"] == 2
    assert "source_ids" not in first
    assert "other_source_ids" not in first


def test_partition_shape_does_not_list_sibling_source_ids() -> None:
    shape = build_partition_shape(
        lot={"lot_id": "lot-a", "local_sources": ["a.md"]},
        lots=[
            {"lot_id": "lot-a", "local_sources": ["a.md"]},
            {"lot_id": "lot-b", "local_sources": ["b.md", "c.md"]},
        ],
        assigned_source_count=1,
        run_source_count=3,
    )
    dumped = json.dumps(shape)
    assert "source:local" not in dumped
    assert "b.md" not in dumped


def test_batches_lot_prompt_names_partial_lot_and_forbids_world_gap() -> None:
    shape = build_partition_shape(
        lot={"lot_id": "session-a", "local_sources": ["a.md"]},
        lots=[
            {"lot_id": "session-a", "local_sources": ["a.md"]},
            {"lot_id": "session-b", "local_sources": ["b.md"]},
        ],
        assigned_source_count=1,
        run_source_count=2,
    )
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-shape",
            attempt_id="attempt:shape",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:roster:lot-a",
                "capability": "DISCOVERY",
                "objective": "Digest this lot.",
            },
            request={
                "question": "Digest the corpus.",
                "deliverable": "Notes.",
                "mode": "BATCHES",
                "local_sources": [],
            },
            tool_contract=TOOL_CONTRACT_NONE,
            partition_shape=shape,
        )
    )
    for line in PARTITION_SHAPE_OVERLAY_LINES:
        assert line in prompt
    payload = json.loads(prompt.split("\n\n", 1)[1])
    assert payload["partition_shape"]["lot_index"] == 1
    assert payload["partition_shape"]["lot_count"] == 2
    assert payload["partition_shape"]["assigned_source_count"] == 1
    assert payload["partition_shape"]["run_source_count"] == 2
    assert "other_source_ids" not in payload["partition_shape"]


def test_panel_prompt_has_no_partition_shape() -> None:
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-panel-shape",
            attempt_id="attempt:panel-shape",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:roster:m1",
                "capability": "DOMAIN_ADJUDICATION",
                "objective": "Adjudicate.",
            },
            request={
                "question": "Adjudicate mechanisms.",
                "deliverable": "Adjudication.",
                "mode": "PANEL",
                "local_sources": [],
            },
        )
    )
    assert PARTITION_SHAPE_OVERLAY_LINES[0] not in prompt
    payload = json.loads(prompt.split("\n\n", 1)[1])
    assert "partition_shape" not in payload


def test_batches_lot_worker_does_not_see_sibling_known_sources() -> None:
    roster, tracer = _batches_roster("lot-a", "lot-b")
    bundle = _bundle(
        [
            ("a.md", "Lot A body."),
            ("b.md", "Lot B body."),
        ]
    )
    seen: dict[str, set[str]] = {}
    shapes: dict[str, dict[str, object]] = {}

    def worker(invocation):
        branch_id = str(invocation.branch["branch_id"])
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            assert invocation.partition_shape is None
            return output(
                claims=[
                    claim("synthesis", None, "Lots stay isolated.", None),
                ]
            )
        seen[branch_id] = {
            str(item["source_id"]) for item in invocation.known_sources
        }
        assigned = {
            str(item["source_id"]) for item in invocation.local_source_documents
        }
        assert seen[branch_id] == assigned
        assert invocation.partition_shape is not None
        shapes[branch_id] = dict(invocation.partition_shape)
        text = next(iter(invocation.local_source_documents))["content_utf8"]
        return output(
            claims=[claim(f"c-{branch_id}", None, text, text[:8])],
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
            "question": "Digest the corpus.",
            "deliverable": "A source-bound digest.",
            "mode": "BATCHES",
            "local_sources": ["a.md", "b.md"],
            "lots": [
                {"lot_id": "session-a", "local_sources": ["a.md"]},
                {"lot_id": "session-b", "local_sources": ["b.md"]},
            ],
        },
        "run-partition-shape",
        roster=roster,
        local_source_bundle=bundle,
    )
    assert result.state == "COMPLETED"
    assert len(seen) == 2
    ids = list(seen.values())
    assert ids[0].isdisjoint(ids[1])
    indexes = {row["lot_index"] for row in shapes.values()}
    assert indexes == {1, 2}
    for row in shapes.values():
        assert row["lot_count"] == 2
        assert row["run_source_count"] == 2
        assert row["assigned_source_count"] == 1


SIBLING_CLAIM_MARKER = "SIBLING-CLAIM-MUST-NOT-CROSS"


def test_batches_lot_retry_does_not_receive_sibling_claims() -> None:
    """Later lot attempts must not see conclusions merged from a sibling.

    CLIENT_SELECTED plans every lot in one wave, so the first attempt of each
    lot starts with empty known_claims even today. The leak is the retry:
    after lot B merges, lot A's INITIAL_PHASE_EMPTY retry currently receives
    B's claims and dispositions — an instruction channel by completion order.
    """

    roster, tracer = _batches_roster("lot-a", "lot-b")
    bundle = _bundle(
        [
            ("a.md", "Lot A body."),
            ("b.md", "Lot B body."),
        ]
    )
    retry_claims: list[dict[str, object]] | None = None
    retry_dispositions: list[dict[str, object]] | None = None
    synthesis_claim_texts: list[str] = []

    def worker(invocation):
        nonlocal retry_claims, retry_dispositions, synthesis_claim_texts
        branch_id = str(invocation.branch["branch_id"])
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            synthesis_claim_texts = [
                str(item.get("text") or "") for item in invocation.known_claims
            ]
            return output(
                claims=[claim("synthesis", None, "Lots stay isolated.", None)],
            )
        if "lot-a" in branch_id and not invocation.incomplete_retry:
            return output(claims=[], stop_reason="in_progress")
        if "lot-a" in branch_id and invocation.incomplete_retry:
            retry_claims = [dict(item) for item in invocation.known_claims]
            retry_dispositions = [dict(item) for item in invocation.current_dispositions]
            return output(
                claims=[claim("c-lot-a-retry", None, "Lot A recovered.", None)],
            )
        return output(
            claims=[claim("c-lot-b", None, SIBLING_CLAIM_MARKER, None)],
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
            "question": "Digest the corpus.",
            "deliverable": "A source-bound digest.",
            "mode": "BATCHES",
            "local_sources": ["a.md", "b.md"],
            "lots": [
                {"lot_id": "session-a", "local_sources": ["a.md"]},
                {"lot_id": "session-b", "local_sources": ["b.md"]},
            ],
        },
        "run-partition-shape-retry-isolation",
        roster=roster,
        local_source_bundle=bundle,
    )
    assert result.state == "COMPLETED"
    assert retry_claims == []
    assert retry_dispositions == []
    dumped = json.dumps(retry_claims)
    assert SIBLING_CLAIM_MARKER not in dumped
    assert any(SIBLING_CLAIM_MARKER in text for text in synthesis_claim_texts)
    assert any("Lot A recovered." in text for text in synthesis_claim_texts)
