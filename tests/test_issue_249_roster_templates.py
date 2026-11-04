"""Issue #249: topic-free roster templates from a sealed COMPLETED run."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError, specialist_profile_content_sha256
from research_swarm.roster import build_roster, seal_roster_member
from research_swarm.roster_template import (
    DELIVERY_RATIO_MILLI,
    TemplateError,
    build_template_document,
    delivery_meets_threshold,
    plan_template_start,
    select_slot_indexes,
    write_template,
)
from research_swarm.service import ResearchService, ServiceError
from scripts.measure_mcp_surface import measure
from tests.test_specialist_profiles import profile

MARKER = "ALPHA-TOPIC-ZEBRA"
OTHER = "BETA-TOPIC-MAPLE"
_MIX = (
    ("SOURCE_TRACE", 16),
    ("PRIMARY_DOC_ANALYSIS", 14),
    ("QUANTITATIVE_ANALYSIS", 8),
    ("ADVERSARIAL_CHECK", 3),
)


def _service(root: Path) -> ResearchService:
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def _snap(profile_id: str, capability: str) -> dict[str, Any]:
    snap = profile(
        profile_id=profile_id,
        capability=capability,
        domain=f"{MARKER} domain",
    )
    snap["mission"] = f"Study {MARKER} via {profile_id}"
    snap["content_sha256"] = specialist_profile_content_sha256(snap)
    return snap


def _source_profiles() -> list[dict[str, Any]]:
    return [
        _snap("zebra-st-a", "SOURCE_TRACE"),
        _snap("zebra-st-b", "SOURCE_TRACE"),
        _snap("zebra-adv", "ADVERSARIAL_CHECK"),
        _snap("zebra-quant", "QUANTITATIVE_ANALYSIS"),
    ]


def _source_roster(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    members = []
    for index, snap in enumerate(snapshots, start=1):
        members.append(
            seal_roster_member(
                member_id=f"zebra-member-{index:02d}",
                profile=snap,
                focus=f"{MARKER} focus {index}",
                mission=snap["mission"],
                starter_queries=[f"{MARKER} query"],
            )
        )
    return build_roster(
        roster_id="synthetic-roster",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "template-test"},
        members=members,
        selection_reason="Synthetic roster for a template test.",
        panel_non_substitutability_reason="Distinct capabilities are not interchangeable.",
    )


def _seal(
    root: Path,
    *,
    state: str = "COMPLETED",
    declared: int = 4,
    merged: int = 4,
) -> tuple[ResearchService, str]:
    service = _service(root)
    snapshots = _source_profiles()
    roster = _source_roster(snapshots)
    request = {
        "question": f"Why {MARKER} matters",
        "search_plan": {"default": "web_first", "members": {}},
        "deliverable": f"A note on {MARKER}",
        "usage_budget": {
            "max_total_tokens": 100_000_000,
            "acknowledge_over_estimate": False,
            "ceiling_source": "explicit",
        },
        "branch_budget": {"max_per_lens": 1, "max_total": 2, "max_waves": 1},
        "context_budget": {"warn_threshold": 0.4},
        "tool_policy": {
            "deny": ["XSearch"],
            "members": {"zebra-member-01": {"allow": ["WebSearch", "WebFetch"]}},
        },
    }
    run = service.catalog.create_run(
        request, owner_id="owner", client_id="cli", roster=roster
    )
    for snap in snapshots:
        service.catalog.add_artifact(
            run.run_id,
            f"profile-{snap['profile_id']}",
            json.dumps(snap),
            "application/json",
            owner_id="owner",
            relative_path=f"profiles/{snap['profile_id']}.json",
            client_id="cli",
        )
    receipt = {
        "schema_version": "run-receipt.v1",
        "run_id": run.run_id,
        "roster_delivery": {"declared": declared, "merged": merged},
        "usage_budget": {"actual": 1234, "ceiling": 100_000_000, "estimate": 2000},
    }
    service.catalog.add_artifact(
        run.run_id,
        "run-receipt-v1",
        json.dumps(receipt),
        "application/json",
        owner_id="owner",
        relative_path="final/run-receipt.v1.json",
        client_id="cli",
    )
    if state == "COMPLETED":
        service.catalog.update_run(run.run_id, "RUNNING", owner_id="owner", client_id="cli")
        service.catalog.seal_run(run.run_id, owner_id="owner", client_id="cli")
        service.catalog.update_run(
            run.run_id, "COMPLETED", {"state": "COMPLETED"}, owner_id="owner", client_id="cli"
        )
    else:
        service.catalog.seal_run(run.run_id, owner_id="owner", client_id="cli")
        service.catalog.update_run(
            run.run_id, state, {"state": state}, owner_id="owner", client_id="cli"
        )
    return service, run.run_id


def _counts(slots: list[dict[str, Any]], indexes: list[int]) -> Counter[str]:
    return Counter(str(slots[index]["capability"]) for index in indexes)


def test_delivery_threshold_is_nine_tenths() -> None:
    assert DELIVERY_RATIO_MILLI == 900
    assert delivery_meets_threshold(39, 36) is True
    assert delivery_meets_threshold(39, 35) is False
    assert delivery_meets_threshold(4, 4) is True
    assert delivery_meets_threshold(4, 3) is False


def test_width_keeps_every_capability_by_largest_remainder() -> None:
    slots: list[dict[str, Any]] = []
    number = 1
    for capability, count in _MIX:
        for _ in range(count):
            slots.append({"slot_id": f"slot-{number:02d}", "capability": capability})
            number += 1
    assert len(slots) == 41
    width_8 = _counts(slots, select_slot_indexes(slots, 8))
    assert dict(width_8) == {
        "SOURCE_TRACE": 3,
        "PRIMARY_DOC_ANALYSIS": 3,
        "QUANTITATIVE_ANALYSIS": 1,
        "ADVERSARIAL_CHECK": 1,
    }
    width_10 = _counts(slots, select_slot_indexes(slots, 10))
    assert dict(width_10) == {
        "SOURCE_TRACE": 4,
        "PRIMARY_DOC_ANALYSIS": 3,
        "QUANTITATIVE_ANALYSIS": 2,
        "ADVERSARIAL_CHECK": 1,
    }
    small = [
        {"capability": "SOURCE_TRACE"},
        {"capability": "SOURCE_TRACE"},
        {"capability": "ADVERSARIAL_CHECK"},
        {"capability": "QUANTITATIVE_ANALYSIS"},
    ]
    chosen = _counts(small, select_slot_indexes(small, 2))
    assert dict(chosen) == {"SOURCE_TRACE": 1, "ADVERSARIAL_CHECK": 1}


def test_template_document_drops_source_topic_text(tmp_path: Path) -> None:
    snapshots = _source_profiles()
    roster = _source_roster(snapshots)
    request = {
        "question": f"Why {MARKER} matters",
        "usage_budget": {
            "max_total_tokens": 100_000,
            "acknowledge_over_estimate": False,
            "ceiling_source": "explicit",
        },
        "branch_budget": {"max_per_lens": 1, "max_total": 2, "max_waves": 1},
        "context_budget": {"warn_threshold": 0.4},
        "tool_policy": {
            "deny": ["XSearch"],
            "members": {"zebra-member-01": {"allow": ["WebSearch", "WebFetch"]}},
        },
    }
    receipt = {
        "roster_delivery": {"declared": 4, "merged": 4},
        "usage_budget": {"actual": 1234, "ceiling": 100_000, "estimate": 2000},
    }
    document = build_template_document(
        run_id="rs_synthetic_source",
        seal_sha256="ab" * 32,
        roster=roster,
        request=request,
        receipt=receipt,
        profiles_by_id={snap["profile_id"]: snap for snap in snapshots},
    )
    encoded = json.dumps(document).casefold()
    assert "zebra" not in encoded
    assert MARKER.casefold() not in encoded
    assert document["default_width"] == 4
    assert document["width_basis"] == "full_roster_primary_page_claims_flat"
    assert document["source"]["tokens_ceiling"] == 100_000
    assert document["source"]["tokens_actual"] == 1234
    assert document["source"]["tokens_estimate"] == 2000
    assert document["branch_budget"] == {"max_per_lens": 1, "max_total": 2, "max_waves": 1}
    assert document["tool_policy"]["members"]["slot-01"]["allow"] == ["WebSearch", "WebFetch"]
    assert "zebra-member-01" not in document["tool_policy"]["members"]
    stored = write_template(tmp_path, document)
    again = write_template(tmp_path, document)
    assert again["version"] == stored["version"] == "1"
    assert again["content_sha256"] == stored["content_sha256"]
    changed = dict(document)
    changed["source"] = dict(document["source"])
    changed["source"]["tokens_actual"] = 50
    nxt = write_template(tmp_path, changed)
    assert nxt["version"] == "2"


def test_prose_tools_and_profile_hash_are_refused() -> None:
    snapshots = _source_profiles()
    roster = _source_roster(snapshots)
    request = {
        "usage_budget": {"max_total_tokens": 100_000, "ceiling_source": "explicit"},
    }
    receipt = {"roster_delivery": {"declared": 4, "merged": 4}}
    profiles = {snap["profile_id"]: snap for snap in snapshots}
    dirty = dict(snapshots[0])
    dirty["required_tools"] = [f"search {MARKER}"]
    dirty["content_sha256"] = specialist_profile_content_sha256(dirty)
    profiles[dirty["profile_id"]] = dirty
    roster["members"][0]["profile_content_sha256"] = dirty["content_sha256"]
    with pytest.raises(TemplateError) as caught:
        build_template_document(
            run_id="rs_synthetic_source",
            seal_sha256="ab" * 32,
            roster=roster,
            request=request,
            receipt=receipt,
            profiles_by_id=profiles,
        )
    assert caught.value.code == "TEMPLATE_TOOLS"
    profiles = {snap["profile_id"]: dict(snap) for snap in snapshots}
    profiles[snapshots[0]["profile_id"]]["content_sha256"] = "cd" * 32
    with pytest.raises(TemplateError) as mismatch:
        build_template_document(
            run_id="rs_synthetic_source",
            seal_sha256="ab" * 32,
            roster=roster,
            request=request,
            receipt=receipt,
            profiles_by_id=profiles,
        )
    assert mismatch.value.code == "TEMPLATE_PROFILE_HASH_MISMATCH"


def test_intake_seals_template_identity_and_rejects_a_preset_combination() -> None:
    sealed = validate_research_request(
        {
            "question": f"How does {OTHER} behave",
            "deliverable": "A bounded note",
            "template": {
                "template_id": "rt-synthetic",
                "version": "1",
                "content_sha256": "ab" * 32,
            },
        }
    )
    assert sealed.schema_version == "research-request.v1.3"
    assert sealed.to_dict()["template"]["template_id"] == "rt-synthetic"
    with pytest.raises(IntakeError):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "preset": {
                    "preset_id": "everyday-decision",
                    "version": "1",
                    "content_sha256": "ab" * 32,
                },
                "template": {
                    "template_id": "rt-synthetic",
                    "version": "1",
                    "content_sha256": "cd" * 32,
                },
            }
        )


@pytest.mark.parametrize("state", ["FAILED", "BLOCKED", "CANCELLED"])
def test_save_refuses_a_run_that_is_not_completed(tmp_path: Path, state: str) -> None:
    service, run_id = _seal(tmp_path / "archive", state=state)
    with pytest.raises(ServiceError) as caught:
        service.save_template(run_id)
    assert caught.value.code == "TEMPLATE_STATE_REFUSED"


def test_save_refuses_delivery_below_the_threshold(tmp_path: Path) -> None:
    service, run_id = _seal(tmp_path / "archive", declared=4, merged=3)
    with pytest.raises(ServiceError) as caught:
        service.save_template(run_id)
    assert caught.value.code == "TEMPLATE_DELIVERY_BELOW_THRESHOLD"
    assert "0.90" in caught.value.message


def test_save_and_start_match_mix_budgets_and_receipt(tmp_path: Path) -> None:
    service, run_id = _seal(tmp_path / "archive")
    saved = service.save_template(run_id)["template"]
    assert "zebra" not in json.dumps(saved).casefold()
    assert saved["source"]["run_id"] == run_id
    assert saved["source"]["declared"] == 4
    assert saved["source"]["merged"] == 4
    again = service.save_template(run_id)["template"]
    assert again["content_sha256"] == saved["content_sha256"]
    listed = service.list_templates()["templates"]
    assert listed[0]["template_id"] == saved["template_id"]
    assert "zebra" not in json.dumps(listed).casefold()
    fetched = service.get_template(saved["template_id"])["template"]
    assert fetched["content_sha256"] == saved["content_sha256"]

    started = service.start_research(
        {
            "question": f"How does {OTHER} behave",
            "deliverable": f"A bounded note on {OTHER}",
        },
        idempotency_key="template-start-1",
        template=saved["template_id"],
        width=2,
        topic_slots=[f"{OTHER} one", f"{OTHER} two"],
    )
    archive = service.catalog.archive(started["run_id"])
    sealed = json.loads((archive.path / "request.v1.json").read_text(encoding="utf-8"))
    roster = json.loads((archive.path / "roster.v1.json").read_text(encoding="utf-8"))
    assert sealed["schema_version"] == "research-request.v1.3"
    assert sealed["template"]["template_id"] == saved["template_id"]
    assert sealed["template"]["content_sha256"] == saved["content_sha256"]
    assert sealed["usage_budget"]["max_total_tokens"] == 100_000_000
    assert sealed["branch_budget"] == {"max_per_lens": 1, "max_total": 2, "max_waves": 1}
    assert sealed["context_budget"]["warn_threshold"] == 0.4
    assert sealed["tool_policy"]["deny"] == ["XSearch"]
    assert "zebra" not in json.dumps(sealed).casefold()
    assert "zebra" not in json.dumps(roster).casefold()
    assert [row["member_id"] for row in roster["members"]] == ["slot-01", "slot-03"]
    capabilities = []
    for member in roster["members"]:
        snap = service.get_profile(member["profile_id"])["profile"]
        encoded = json.dumps(snap).casefold()
        assert "zebra" not in encoded
        assert OTHER.casefold() in encoded
        assert snap["required_tools"] == ["WebSearch", "WebFetch"]
        capabilities.append(snap["capability"])
    assert capabilities == ["SOURCE_TRACE", "ADVERSARIAL_CHECK"]

    repeated = service.start_research(
        {"question": f"How does {OTHER} behave", "deliverable": "A bounded note"},
        idempotency_key="template-start-repeat",
        template=saved["template_id"],
        width=2,
    )
    repeated_roster = json.loads(
        (service.catalog.archive(repeated["run_id"]).path / "roster.v1.json").read_text(
            encoding="utf-8"
        )
    )
    joined = json.dumps(repeated_roster)
    assert OTHER in joined
    assert "SOURCE_TRACE" in joined
    assert "zebra" not in joined.casefold()

    overridden = service.start_research(
        {
            "question": f"How does {OTHER} behave",
            "deliverable": "A bounded note",
            "usage_budget": {"max_total_tokens": 30_000_000},
        },
        idempotency_key="template-start-ceiling",
        template=saved["template_id"],
        width=2,
        topic_slots=[f"{OTHER} alpha", f"{OTHER} beta"],
    )
    overridden_request = json.loads(
        (service.catalog.archive(overridden["run_id"]).path / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert overridden_request["usage_budget"]["max_total_tokens"] == 30_000_000
    assert overridden_request["branch_budget"]["max_total"] == 2
    assert saved["source"]["tokens_ceiling"] == 100_000_000
    with pytest.raises(ServiceError) as too_high:
        service.start_research(
            {
                "question": f"How does {OTHER} behave",
                "deliverable": "A bounded note",
                "usage_budget": {"max_total_tokens": 100_000_001},
            },
            idempotency_key="template-start-too-high",
            template=saved["template_id"],
            width=2,
            topic_slots=[f"{OTHER} high one", f"{OTHER} high two"],
        )
    assert too_high.value.code == "TEMPLATE_BUDGET"

    record = service.catalog.get_run(started["run_id"], "owner", "cli")
    lease = service.catalog.acquire_lease(started["run_id"], "template-test")
    service.catalog.update_run(
        started["run_id"],
        "RUNNING",
        owner_id="owner",
        client_id="cli",
        fencing_token=lease.fencing_token,
    )
    service._finalize(
        started["run_id"],
        "COMPLETED",
        {
            "run_id": started["run_id"],
            "request": record.request,
            "state": "COMPLETED",
            "route_mode": "PANEL",
            "route_reason": "Template roster.",
            "branches": [],
            "attempts": [],
            "sources": [],
            "claims": [],
            "evidence": [],
            "followups": [],
            "coverage": [],
            "retained_artifacts": [],
            "source_aliases": {},
            "staged_results": {},
            "provider_receipts": [],
            "summaries": [],
            "warnings": [],
            "stop_reason": "Template receipt check.",
            "error": None,
            "created_at": record.created_at,
            "completed_at": record.updated_at,
        },
        lease.fencing_token,
    )
    receipt = json.loads(
        (archive.path / "final" / "run-receipt.v1.json").read_text(encoding="utf-8")
    )
    assert receipt["template"]["template_id"] == saved["template_id"]
    assert receipt["template"]["content_sha256"] == saved["content_sha256"]
    assert receipt["template"]["version"] == saved["version"]


def test_source_root_is_read_only(tmp_path: Path) -> None:
    source, run_id = _seal(tmp_path / "source")
    before = sorted(
        path.relative_to(source.root).as_posix()
        for path in source.root.rglob("*")
        if path.is_file()
    )
    dest = _service(tmp_path / "dest")
    saved = dest.save_template(run_id, source_root=source.root)["template"]
    after = sorted(
        path.relative_to(source.root).as_posix()
        for path in source.root.rglob("*")
        if path.is_file()
    )
    assert after == before
    assert not (source.root / "roster-templates").exists()
    assert (dest.root / "roster-templates" / saved["template_id"] / "1.json").is_file()
    assert "zebra" not in json.dumps(saved).casefold()


def test_cli_save_list_get_and_start_forwarding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    service, run_id = _seal(tmp_path / "archive")
    assert main(["template", "save", run_id], service=service) == 0
    saved = json.loads(capsys.readouterr().out)["template"]
    assert main(["template", "list"], service=service) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["templates"][0]["template_id"] == saved["template_id"]
    assert main(["template", "get", saved["template_id"]], service=service) == 0
    fetched = json.loads(capsys.readouterr().out)["template"]
    assert fetched["content_sha256"] == saved["content_sha256"]
    assert "zebra" not in json.dumps(fetched).casefold()

    class _Forward:
        def start_research(self, request: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            self.request = request
            self.kwargs = kwargs
            return {"run_id": "rs_test", "state": "QUEUED"}

    forward = _Forward()
    assert main(
        [
            "start",
            "--template",
            saved["template_id"],
            "--width",
            "8",
            "--topic-slot",
            f"{OTHER} one",
            "--topic-slot",
            f"{OTHER} two",
            "--question",
            f"How does {OTHER} behave",
            "--idempotency-key",
            "k-template",
        ],
        service=forward,  # type: ignore[arg-type]
    ) == 0
    capsys.readouterr()
    assert forward.kwargs["template"] == saved["template_id"]
    assert forward.kwargs["width"] == 8
    assert forward.kwargs["topic_slots"] == [f"{OTHER} one", f"{OTHER} two"]
    assert forward.kwargs["roster"] is None
    assert forward.request["question"] == f"How does {OTHER} behave"
    assert main(
        [
            "start",
            "--template",
            "rt-synthetic",
            "--preset",
            "everyday-decision",
            "--question",
            "q",
            "--idempotency-key",
            "k-both",
        ],
        service=forward,  # type: ignore[arg-type]
    ) == 2


def test_plan_rejects_a_ceiling_above_the_template(tmp_path: Path) -> None:
    snapshots = _source_profiles()
    document = build_template_document(
        run_id="rs_synthetic_source",
        seal_sha256="ab" * 32,
        roster=_source_roster(snapshots),
        request={
            "usage_budget": {"max_total_tokens": 100_000_000, "ceiling_source": "explicit"},
            "branch_budget": {"max_per_lens": 0, "max_total": 0, "max_waves": 0},
            "context_budget": {"warn_threshold": 0.25},
        },
        receipt={"roster_delivery": {"declared": 4, "merged": 4}},
        profiles_by_id={snap["profile_id"]: snap for snap in snapshots},
    )
    with pytest.raises(TemplateError) as caught:
        plan_template_start(
            document,
            question=f"How does {OTHER} behave",
            topic_slots=None,
            width=2,
            usage_budget={"max_total_tokens": 100_000_001},
            branch_budget=None,
            context_budget=None,
            tool_policy=None,
        )
    assert caught.value.code == "TEMPLATE_BUDGET"
    plan = plan_template_start(
        document,
        question=f"How does {OTHER} behave",
        topic_slots=None,
        width=2,
        usage_budget={"max_total_tokens": 30_000_000},
        branch_budget=None,
        context_budget=None,
        tool_policy=None,
    )
    assert plan["usage_budget"]["max_total_tokens"] == 30_000_000
    assert plan["branch_budget"] == {"max_per_lens": 0, "max_total": 0, "max_waves": 0}
    assert all(OTHER in snap["mission"] for snap in plan["snapshots"])
    assert all("zebra" not in json.dumps(snap).casefold() for snap in plan["snapshots"])
    write_template(tmp_path, document)


def test_list_and_get_template_stay_on_the_default_surface() -> None:
    measured = measure(advanced=False)
    assert measured["total_bytes"] <= 8000
    assert "list_templates" in measured["tool_names"]
    assert "get_template" in measured["tool_names"]
    assert "save_template" not in measured["tool_names"]
    advanced = measure(advanced=True)
    assert "save_template" in advanced["tool_names"]
