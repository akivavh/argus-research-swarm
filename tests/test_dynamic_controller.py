from __future__ import annotations

import threading
import hashlib
from pathlib import Path
from typing import Any

import pytest

import research_swarm.catalog as catalog_module
from research_swarm.catalog import Catalog
from research_swarm.contracts.compiler import CompilationError, compile_shared_contract
from research_swarm.contracts.policy import PREFILLED_FIELDS, PolicyViolation
from research_swarm.controller import (
    ControlledCrash,
    ControllerError,
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
    ResearchController,
    resolve_registered_source_id,
)
from research_swarm.models import (
    EvidenceBranch,
    specialist_profile_content_sha256,
    validate_branch_attempt,
    validate_evidence_branch,
)
from research_swarm.provider import ProviderArtifact, ProviderError, ScriptedProvider, WorkerOutput
from research_swarm.profiles import ProfileRegistry
from research_swarm.retention import RetentionStore
from research_swarm.routing import choose_route
from tests.test_specialist_profiles import profile as candidate_profile, qualify_candidate


def request(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "question": "What does the current official policy establish?",
        "deliverable": "An evidence-grounded answer.",
        "constraints": [],
        "mode": "AUTO",
        "visibility": "shared",
        # Existing fixture studies web evidence/control, not the new X-first default.
        "search_plan": {"default": "web_first", "members": {}},
    }
    value.update(changes)
    return value


def source(
    source_id: str,
    url: str,
    *,
    parent: str | None = None,
    kind: str = "lead",
    authority: str = "none",
    scope: str = "about_source_content",
    access_state: str = "proposed",
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "parent_source_id": parent,
        "kind": kind,
        "url": url,
        "title": source_id,
        "publisher": "fixture publisher",
        "authority": authority,
        "scope": scope,
        "observed_at": "2026-08-13",
        "access_state": access_state,
        "exact_gap": None if access_state == "retrieved" else "Must retrieve this lead.",
    }


def claim(
    claim_id: str,
    source_id: str | None,
    text: str,
    quote: str | None,
    *,
    relation: str = "supports",
    actionable_gap: bool = False,
) -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "parent_claim_id": None,
        "text": text,
        "claim_type": "material",
        "source_id": source_id,
        "relation": relation,
        "quote": quote,
        "locator": None,
        "temporal_state": "current_snapshot",
        "exact_gap": None if quote else "Exact retained support is missing.",
        "actionable_gap": actionable_gap,
        "source_says": True if quote else None,
        "evidence_supports": (
            relation in {"supports", "contradicts"} if quote else None
        ),
        "semantic_rationale": "Fixture explicitly adjudicates the quoted proposition.",
        "limitation_scope": None,
    }


def proposal(
    branch_id: str,
    source_ids: list[str],
    *,
    capability: str = "SOURCE_TRACE",
    objective: str | None = None,
    why: str | None = None,
    root_claim_id: str | None = None,
) -> dict[str, Any]:
    return {
        "branch_id": branch_id,
        "parent_branch_id": None,
        "capability": capability,
        "objective": objective or f"Trace {branch_id} to primary material.",
        "rationale": "A newly discovered lead can change the evidence disposition.",
        "why_non_substitutable": why,
        "source_ids": source_ids,
        **({"root_claim_id": root_claim_id} if root_claim_id is not None else {}),
    }


def output(
    *,
    sources: list[dict[str, Any]] | None = None,
    claims: list[dict[str, Any]] | None = None,
    proposals: list[dict[str, Any]] | None = None,
    gaps: list[dict[str, Any]] | None = None,
    coverage: list[dict[str, Any]] | None = None,
    summary: str = "fixture result",
    stop_reason: str = "No novel useful next action remains.",
    verification_results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    source_rows = list(sources or [])
    gap_rows = list(gaps or [])
    if claims is None:
        claim_rows = [
            claim(
                f"claim-{row['source_id']}",
                row["source_id"],
                f"Fixture bound {row['source_id']}.",
                "fixture quote",
            )
            for row in source_rows
            if row.get("access_state") == "retrieved"
        ]
    else:
        claim_rows = list(claims)
    payload = {
        "summary": summary,
        "sources": source_rows,
        "claims": claim_rows,
        "branch_proposals": proposals or [],
        "gaps": gap_rows,
        "coverage": coverage or [],
        "stop_reason": stop_reason,
    }
    if verification_results is not None:
        payload["verification_results"] = list(verification_results)
    return payload


def qualified_profile(
    *,
    capability: str = "SCIENTIFIC_METHOD",
    required_inputs: list[str] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": "systematic-reviewer",
        "version": "1.0.0",
        "content_sha256": "",
        "domain": "scientific literature",
        "capability": capability,
        "mission": "Audit study design against a reproducible method.",
        "verifiable_deliverables": ["A bounded study-design assessment."],
        "method_checklist": ["Separate association from causation."],
        "source_hierarchy": ["Primary study before commentary."],
        "limits": ["Do not infer missing methods."],
        "contraindications": ["No primary study is available."],
        "stop_rules": ["No novel primary-source action remains."],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": required_inputs or [],
        "output_schema": {"type": "object"},
        "provenance": {
            "origin": "clean-room fixture",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": None,
        },
        "qualification": {
            "workload_ids": ["held-out-science-1"],
            "run_ids": ["qualification-run-1"],
            "metrics": {"citation_fidelity": 1.0},
            "known_failures": [],
            "decision_reason": "Controlled treatment beat the generic method.",
            "qualification_binding": {
                "kernel_sha256": "1" * 64,
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6",
                "observed_backend_model": "grok-4.6-build",
                "tool_contract_version": "web-tools.v1",
                "tool_contract_sha256": "4" * 64,
                "output_schema_sha256": "2" * 64,
                "benchmark_pack": {
                    "pack_id": "science-held-out",
                    "version": "1",
                    "content_sha256": "3" * 64,
                },
                "scope": {"domain": "scientific literature"},
            },
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


class FakeProfileSelection:
    def __init__(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot

    def profile_ref(self, selection_reason: str) -> dict[str, str]:
        return {
            "profile_id": self.snapshot["profile_id"],
            "version": self.snapshot["version"],
            "content_sha256": self.snapshot["content_sha256"],
            "selection_reason": selection_reason,
            **(
                {"qualification_state": self.snapshot["qualification_state"]}
                if "qualification_state" in self.snapshot
                else {}
            ),
        }


class FakeProfileRegistry:
    def __init__(self, selections: dict[str, dict[str, Any]]) -> None:
        self.selections = selections
        self.calls: list[dict[str, Any]] = []

    def select(
        self,
        capability: str,
        domain: str,
        *,
        required_tools: tuple[str, ...],
        required_inputs: tuple[str, ...],
        allowed_states: tuple[str, ...] | None = None,
    ) -> FakeProfileSelection | None:
        self.calls.append(
            {
                "capability": capability,
                "domain": domain,
                "required_tools": required_tools,
                "required_inputs": required_inputs,
                "allowed_states": allowed_states,
            }
        )
        snapshot = self.selections.get(capability)
        return FakeProfileSelection(snapshot) if snapshot is not None else None


def profile_sink(
    run_id: str,
    branch_id: str,
    attempt_id: str,
    snapshot: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    profile_ref = FakeProfileSelection(snapshot).profile_ref(reason)
    return {
        "profile_ref": profile_ref,
        "snapshot_artifact": {
            "artifact_id": f"profile-snapshot:{snapshot['profile_id']}:{snapshot['version']}",
            "relative_path": f"profiles/{snapshot['content_sha256']}.json",
            "sha256": "4" * 64,
        },
        "selection_artifact": {
            "artifact_id": f"profile-selection:{attempt_id}",
            "relative_path": f"runtime/profile-selections/{attempt_id}.json",
            "sha256": "5" * 64,
        },
    }


def artifact(source_id: str, url: str, text: str) -> ProviderArtifact:
    return ProviderArtifact(
        source_id=source_id,
        url=url,
        media_type="text/plain",
        raw_bytes=(text + "\n").encode(),
        payload_kind="host_http_response",
        raw_http_response_verified=True,
    )


@pytest.mark.parametrize(
    "prefill",
    [
        {"work_units": [{"answer": "gold"}]},
        {"constraints": [{"source-id": "source:preselected"}]},
        {"deliverable": {"decision": "ADOPT"}},
    ],
)
def test_direct_controller_enforces_canonical_public_antiprefill_set(
    prefill: dict[str, Any],
) -> None:
    from research_swarm.intake import FORBIDDEN_PREFILL_FIELDS

    assert FORBIDDEN_PREFILL_FIELDS == PREFILLED_FIELDS
    provider = ScriptedProvider([])
    with pytest.raises(PolicyViolation) as captured:
        ResearchController(provider).execute(
            {**request(), **prefill}, "run-prefilled"
        )
    assert captured.value.code == "PREFILLED_RESEARCH_INPUT"
    assert provider.invocations == []


def test_signal_lead_primary_material_is_dynamic_and_compiles_frozen_contract(
    tmp_path: Path,
) -> None:
    article_url = "https://news.example.test/policy-analysis"
    portal_url = "https://catalog.example.test/policy-record"
    official_url = "https://docs.example.test/policy"
    quote = "The official policy requires exact retained evidence."
    principal = output(
        sources=[
            source(
                "social",
                "https://x.com/example/status/1",
                kind="signal",
                authority="social_self_report",
                scope="about_the_post",
                access_state="observed",
            ),
            source("article", article_url, parent="social"),
        ],
        proposals=[proposal("trace-article", ["article"])],
    )
    intermediate = output(
        sources=[source("portal", portal_url, parent="article")],
        proposals=[proposal("trace-portal", ["portal"])],
    )
    primary = {
        "output": output(
            sources=[
                source(
                    "official",
                    official_url,
                    parent="portal",
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim("policy", "official", quote, quote)],
        ),
        "artifacts": [artifact("official", official_url, quote)],
    }
    events: list[tuple[str, dict[str, Any]]] = []
    controller = ResearchController(
        ScriptedProvider([principal, intermediate, primary]),
        RetentionStore(tmp_path),
        event_sink=lambda name, value: events.append((name, dict(value))),
    )
    result = controller.execute(request(), "run-dynamic")

    assert result.state == "COMPLETED"
    assert result.route_mode == "SINGLE"
    assert len(result.attempts) == 3
    assert len({attempt.session_id for attempt in result.attempts}) == 1
    assert result.evidence[0]["disposition"] == "adopt"
    assert result.evidence[0]["citation"]["quote"] == quote
    assert [item["kind"] for item in result.sources] == [
        "signal",
        "lead",
        "lead",
        "material",
    ]
    by_url = {item["url"]: item for item in result.sources}
    assert by_url[article_url]["parent_source_id"] == by_url[
        "https://x.com/example/status/1"
    ]["source_id"]
    assert by_url[portal_url]["parent_source_id"] == by_url[article_url]["source_id"]
    assert by_url[official_url]["parent_source_id"] == by_url[portal_url]["source_id"]
    names = [name for name, _ in events]
    assert names.index("signal_observed") < names.index("lead_extracted")
    assert names.count("branch_created") == 2
    assert "source_retrieved" in names
    assert "branch_merged" in names
    assert "branch_stopped" in names

    contract = compile_shared_contract(result, artifact_root=tmp_path)
    assert contract.receipt["ok"] is True
    assert contract.document["schema_version"] == "shared-research-contract.v1.2.0"
    assert contract.document["ledger_events"][0]["disposition"] == "adopt"
    assert contract.document["audit"]["adapters"][0]["transform_version"] == "dynamic-compiler-v1"
    assert [item["kind"] for item in contract.document["router_decision"]["composition"]] == [
        "principal",
        "scout",
        "scout",
    ]
    root_lane = contract.document["router_decision"]["composition"][0]["lane_id"]
    assert {
        item["parent_lane_id"]
        for item in contract.document["router_decision"]["composition"][1:]
    } == {root_lane}


def test_social_retained_quote_cannot_decide_world_claim(tmp_path: Path) -> None:
    url = "https://reddit.com/r/example/comments/1"
    quote = "A commenter says the treatment works."
    provider = ScriptedProvider(
        [
            {
                "output": output(
                    sources=[
                        source(
                            "post",
                            url,
                            kind="material",
                            authority="social_self_report",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("world", "post", quote, quote)],
                ),
                "artifacts": [artifact("post", url, quote)],
            }
        ]
    )
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(request(), "run-social")
    assert result.state == "COMPLETED"
    assert result.evidence[0]["citation"] is not None
    assert result.evidence[0]["disposition"] == "unknown"


def test_quote_absent_from_retained_bytes_is_never_promoted(tmp_path: Path) -> None:
    url = "https://docs.example.test/policy"
    provider = ScriptedProvider(
        [
            {
                "output": output(
                    sources=[
                        source(
                            "official",
                            url,
                            kind="material",
                            authority="primary_publisher",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("claim", "official", "Claim", "invented quote")],
                ),
                "artifacts": [artifact("official", url, "Actual retained bytes")],
            }
        ]
    )
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(request(), "run-false")
    assert result.evidence[0]["citation"] is None
    assert result.evidence[0]["disposition"] == "unknown"


def test_provider_rendered_text_without_origin_bytes_cannot_decide(
    tmp_path: Path,
) -> None:
    url = "https://example.test/official"
    quote = "Provider-rendered text alone is not origin evidence."
    rendered_only = ProviderArtifact(
        source_id="official",
        url=url,
        media_type="text/plain",
        raw_bytes=(quote + "\n").encode(),
        payload_kind="provider_extracted_text",
        raw_http_response_verified=False,
    )
    provider = ScriptedProvider(
        [
            {
                "output": output(
                    sources=[
                        source(
                            "official",
                            url,
                            kind="material",
                            authority="primary_publisher",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("origin-bound", "official", quote, quote)],
                ),
                "artifacts": [rendered_only],
            }
        ]
    )
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(
        request(), "run-rendered-only"
    )
    assert result.evidence[0]["disposition"] == "unknown"
    assert result.sources[0]["origin_bytes_verified"] is False


def test_homogeneous_siblings_physically_overlap_in_calibrated_batch() -> None:
    barrier = threading.Barrier(2, timeout=3)
    overlapping: list[str] = []

    def worker(invocation: Any) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if branch_id == "branch:principal":
            return output(
                sources=[
                    source("lead-a", "https://example.test/a"),
                    source("lead-b", "https://example.test/b"),
                ],
                proposals=[
                    proposal("a", ["lead-a"]),
                    proposal("b", ["lead-b"]),
                ],
            )
        overlapping.append(invocation.session_id)
        barrier.wait()
        return output(summary=branch_id)

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        capacity_profile={"status": "CALIBRATED", "max_concurrent_workers": 2},
    ).execute(request(), "run-batch")
    assert result.state == "COMPLETED"
    assert result.route_mode == "BATCH"
    assert len(overlapping) == 2
    assert len(set(overlapping)) == 2


def test_parallel_route_fails_controlled_without_calibrated_capacity() -> None:
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source("lead-a", "https://example.test/a"),
                    source("lead-b", "https://example.test/b"),
                ],
                proposals=[proposal("a", ["lead-a"]), proposal("b", ["lead-b"])],
            )
        ]
    )
    result = ResearchController(provider).execute(request(mode="BATCH"), "run-gate")
    assert result.state == "FAILED"
    assert result.error["code"] == "CONTROLLED_CAPACITY_GATE_FAILED"
    assert len(provider.invocations) == 1


def test_panel_requires_non_substitutable_capabilities_and_overlaps() -> None:
    barrier = threading.Barrier(2, timeout=3)

    def worker(invocation: Any) -> dict[str, Any]:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[source("paper", "https://example.test/paper")],
                proposals=[
                    proposal(
                        "methods",
                        ["paper"],
                        capability="SCIENTIFIC_METHOD",
                        why="Method validity cannot be replaced by quantitative extraction.",
                    ),
                    proposal(
                        "numbers",
                        ["paper"],
                        capability="QUANTITATIVE_ANALYSIS",
                        why="Effect-size extraction cannot be replaced by method review.",
                    ),
                ],
            )
        barrier.wait()
        return output()

    result = ResearchController(
        ScriptedProvider(worker),
        capacity_profile={"status": "CALIBRATED", "max_concurrent_workers": 2},
    ).execute(request(), "run-panel")
    assert result.state == "COMPLETED"
    assert result.route_mode == "PANEL"


def test_panel_keeps_distinct_serial_sessions_without_parallel_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child_order: list[str] = []
    run_id = "rs_01M008GJ1A8MKFPDVS50GMCDRC"
    monkeypatch.setattr(catalog_module, "_ulid", lambda prefix="rs": run_id)
    catalog = Catalog(tmp_path / "catalog")
    panel_request = request(mode="PANEL")
    run = catalog.start_run(panel_request, "owner", "client", "s3-panel")

    def worker(invocation: Any) -> dict[str, Any]:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[source("paper", "https://example.test/paper")],
                proposals=[
                    proposal(
                        "branch:scientific-method",
                        ["paper"],
                        capability="SCIENTIFIC_METHOD",
                        why="Study-design validity cannot be replaced by effect-size analysis.",
                    ),
                    proposal(
                        "branch:quantitative-analysis",
                        ["paper"],
                        capability="QUANTITATIVE_ANALYSIS",
                        why="Effect-size analysis cannot be replaced by study-design review.",
                    ),
                ],
            )
        child_order.append(invocation.branch["capability"])
        return output(summary=invocation.branch["objective"])

    provider = ScriptedProvider(worker)
    result = ResearchController(
        provider,
        checkpoint_sink=lambda value: catalog.save_controller_checkpoint(
            run.run_id,
            value,
            owner_id="owner",
            client_id="client",
        ),
    ).execute(
        panel_request, run.run_id
    )

    assert result.state == "COMPLETED"
    assert result.route_mode == "PANEL"
    assert result.executed_topology == "PANEL"
    assert child_order == ["SCIENTIFIC_METHOD", "QUANTITATIVE_ANALYSIS"]
    assert len({item.session_id for item in result.attempts}) == 3
    assert len({item.idempotency_key for item in result.branches}) == 3
    assert len({item.idempotency_key for item in result.attempts}) == 3
    assert len({item.idempotency_key for item in catalog.list_branches(run_id)}) == 3
    assert len({item.idempotency_key for item in catalog.list_attempts(run_id)}) == 3
    assert {item.role for item in result.attempts[1:]} == {"panel"}
    assert any("serial sessions" in warning for warning in result.warnings)


def test_no_gain_paraphrases_do_not_create_unbounded_workers() -> None:
    provider = ScriptedProvider(
        [
            output(
                sources=[source("lead", "https://example.test/lead")],
                proposals=[
                    proposal("one", ["lead"], objective="Trace the official link."),
                    proposal("two", ["lead"], objective="Find the primary URL."),
                ],
            ),
            output(),
        ]
    )
    result = ResearchController(provider).execute(request(), "run-no-gain")
    assert result.state == "COMPLETED"
    assert len(result.branches) == 2
    assert len(provider.invocations) == 2
    assert any(item["state"] == "duplicate" for item in result.coverage)


def test_same_attempt_accepts_parent_declared_after_child() -> None:
    result = ResearchController(
        ScriptedProvider(
            [
                output(
                    sources=[
                        source("child", "https://example.test/child", parent="parent"),
                        source("parent", "https://example.test/parent"),
                    ]
                )
            ]
        )
    ).execute(request(), "run-parent-after-child")
    assert result.state == "COMPLETED"
    by_local = {item["source_id"].rsplit(":", 1)[-1]: item for item in result.sources}
    assert by_local["child"]["parent_source_id"] == by_local["parent"]["source_id"]


def test_resolve_registered_source_id_stays_inside_same_run_registry() -> None:
    registered = {"source:survivor"}
    aliases = {
        "source:ghost": "source:survivor",
        "source:unobserved": "source:never-seen",
        "source:loop-a": "source:loop-b",
        "source:loop-b": "source:loop-a",
    }
    assert (
        resolve_registered_source_id(registered, aliases, "source:survivor")
        == "source:survivor"
    )
    assert (
        resolve_registered_source_id(registered, aliases, "source:ghost")
        == "source:survivor"
    )
    assert resolve_registered_source_id(registered, aliases, "source:unobserved") is None
    assert resolve_registered_source_id(registered, aliases, "source:loop-a") is None
    assert resolve_registered_source_id(registered, aliases, None) is None


def test_validate_source_graph_resolves_aliased_parent_already_in_index() -> None:
    survivor = {
        "source_id": "source:survivor",
        "parent_source_id": None,
        "url": "https://example.test/gatk",
    }
    child = {
        "source_id": "source:child",
        "parent_source_id": "source:ghost",
        "url": "https://example.test/child",
    }
    ResearchController._validate_source_graph(
        {"source:survivor": survivor, "source:child": child},
        {"source:ghost": "source:survivor"},
    )


def test_validate_source_graph_rejects_alias_to_unobserved_id() -> None:
    child = {
        "source_id": "source:child",
        "parent_source_id": "source:ghost",
        "url": "https://example.test/child",
    }
    with pytest.raises(ControllerError) as captured:
        ResearchController._validate_source_graph(
            {"source:child": child},
            {"source:ghost": "source:never-registered"},
        )
    assert captured.value.code == "SOURCE_PARENT_MISSING"


def test_missing_source_parent_fails_closed_without_roster() -> None:
    result = ResearchController(
        ScriptedProvider(
            [
                output(
                    sources=[
                        source(
                            "child",
                            "https://example.test/child",
                            parent="src:search:fernandes",
                            kind="material",
                            authority="primary_repository",
                            access_state="retrieved",
                        )
                    ]
                )
            ]
        )
    ).execute(request(), "run-missing-parent")
    assert result.state == "FAILED"
    assert result.error is not None
    assert result.error["code"] == "SOURCE_PARENT_MISSING"


def test_seed_retrieval_upgrades_same_url_instead_of_dropping_material(tmp_path: Path) -> None:
    url = "https://docs.example.test/seed"
    quote = "Seed content is now retained primary material."
    provider = ScriptedProvider(
        [
            {
                "output": output(
                    sources=[
                        source(
                            "retrieved-seed",
                            url,
                            kind="material",
                            authority="primary_publisher",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("seed-claim", "retrieved-seed", quote, quote)],
                ),
                "artifacts": [artifact("retrieved-seed", url, quote)],
            }
        ]
    )
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(
        request(seed_urls=[url]), "run-seed-upgrade"
    )
    assert len(result.sources) == 1
    assert result.sources[0]["source_id"] == "source:seed:1"
    assert result.sources[0]["kind"] == "material"
    assert result.evidence[0]["source_id"] == "source:seed:1"
    assert result.evidence[0]["disposition"] == "adopt"


def test_planned_preinvoke_crash_resumes_same_attempt_without_duplication() -> None:
    checkpoints: list[dict[str, Any]] = []

    def crash(point: str, _: dict[str, Any]) -> None:
        if point == "after_attempt_planned_before_invoke":
            raise ControlledCrash(point)

    with pytest.raises(ControlledCrash):
        ResearchController(
            ScriptedProvider([output()]),
            checkpoint_sink=lambda value: checkpoints.append(dict(value)),
            fault_injector=crash,
        ).execute(request(), "run-preinvoke")
    checkpoint = checkpoints[-1]
    planned_session = checkpoint["attempts"][0]["session_id"]
    provider = ScriptedProvider([output()])
    result = ResearchController(provider).execute(
        request(), "run-preinvoke", checkpoint=checkpoint
    )
    assert result.state == "COMPLETED"
    assert len(result.attempts) == 1
    assert provider.invocations[0].session_id == planned_session


def test_postretrieval_crash_merges_staged_output_without_second_provider_call() -> None:
    checkpoints: list[dict[str, Any]] = []
    crashed = False

    def crash(point: str, _: dict[str, Any]) -> None:
        nonlocal crashed
        if point == "after_retrieval_before_merge" and not crashed:
            crashed = True
            raise ControlledCrash(point)

    with pytest.raises(ControlledCrash):
        ResearchController(
            ScriptedProvider([output(summary="already retrieved")]),
            checkpoint_sink=lambda value: checkpoints.append(dict(value)),
            fault_injector=crash,
        ).execute(request(), "run-postretrieve")
    provider = ScriptedProvider([])
    result = ResearchController(provider).execute(
        request(), "run-postretrieve", checkpoint=checkpoints[-1]
    )
    assert result.state == "COMPLETED"
    assert provider.invocations == []
    assert result.summaries == [
        {"branch_id": "branch:principal", "summary": "already retrieved"}
    ]


def test_blocked_or_empty_run_is_not_compiled(tmp_path: Path) -> None:
    result = ResearchController(ScriptedProvider([output()])).execute(request(), "run-empty")
    assert result.state == "COMPLETED"
    assert result.contract_ready is False
    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path)
    assert captured.value.code == "RUN_NOT_CONTRACT_READY"


def test_single_children_reuse_principal_session_and_resume_sequentially() -> None:
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source("a", "https://example.test/a"),
                    source("b", "https://example.test/b"),
                ],
                proposals=[proposal("a", ["a"]), proposal("b", ["b"])],
            ),
            output(),
            output(),
        ]
    )
    result = ResearchController(provider).execute(request(), "run-single-resume")
    assert result.state == "COMPLETED"
    assert len({item.session_id for item in result.attempts}) == 1
    assert [item.resume for item in provider.invocations] == [False, True, True]


def test_execution_graph_objects_validate_against_durable_models() -> None:
    result = ResearchController(ScriptedProvider([output()])).execute(
        request(), "run-schema-graph"
    )
    assert all(validate_evidence_branch(branch.to_dict()) for branch in result.branches)
    assert all(validate_branch_attempt(attempt.to_dict()) for attempt in result.attempts)


@pytest.mark.parametrize(
    ("cause", "state"),
    [
        ("403 from source host", "inaccessible"),
        ("paywall requires institutional login", "inaccessible"),
        ("deleted upstream document", "inaccessible"),
        ("retrieval timeout", "failed"),
    ],
)
def test_access_blockers_stop_honestly_without_material_or_loop(
    cause: str, state: str
) -> None:
    url = "https://example.test/blocked"
    provider = ScriptedProvider(
        [
            output(
                sources=[source("blocked", url, access_state="inaccessible")],
                coverage=[{"item_id": "blocked", "state": state, "reason": cause}],
                gaps=[
                    {
                        "gap_id": "access",
                        "claim_id": None,
                        "source_ids": ["blocked"],
                        "cause": cause,
                        "exact_action": "Provide authorized access to the named source URL.",
                        "decision_change": "Primary material could change UNKNOWN.",
                        "actionable": True,
                    }
                ],
            )
        ]
    )
    result = ResearchController(provider).execute(request(), f"run-{state}-{cause[:3]}")
    assert result.state == "WAITING_FOR_INPUT"
    assert result.branches[0].status == "WAITING_FOR_INPUT"
    assert not result.evidence
    assert len(provider.invocations) == 1
    assert result.coverage[0]["state"] == state
    assert len(result.followups) == 1
    assert result.followups[0]["claim_id"] is None
    assert result.followups[0]["gap"] == cause
    assert result.followups[0]["exact_action"] == (
        "Provide authorized access to the named source URL."
    )
    assert len(result.pending_input_requests) == 1
    pending = result.pending_input_requests[0]
    assert str(pending.state) == "OPEN"
    assert pending.followup_id == result.followups[0]["followup_id"]
    assert pending.branch_id == result.branches[0].branch_id
    assert pending.response_schema["required"] == ["answer"]
    assert result.stop_reason == (
        "Provider-declared actionable gaps require bounded owner input."
    )


def test_multiple_followups_same_branch_bind_after_first_flips_pending() -> None:
    """Sibling followups on one branch must bind after WAITING_FOR_INPUT → PENDING."""

    waiting = ResearchController(
        ScriptedProvider(
            [
                output(
                    gaps=[
                        {
                            "gap_id": "gap-a",
                            "claim_id": None,
                            "source_ids": [],
                            "cause": "Missing inventory row A.",
                            "exact_action": "Supply inventory row A.",
                            "decision_change": "Could unblock ADD checks.",
                            "actionable": True,
                        },
                        {
                            "gap_id": "gap-b",
                            "claim_id": None,
                            "source_ids": [],
                            "cause": "Missing inventory row B.",
                            "exact_action": "Supply inventory row B.",
                            "decision_change": "Could unblock ADD checks.",
                            "actionable": True,
                        },
                    ]
                )
            ]
        )
    ).execute(request(), "run-multi-followup-same-branch")
    assert waiting.state == "WAITING_FOR_INPUT"
    assert len(waiting.pending_input_requests) == 2
    branch_id = waiting.branches[0].branch_id
    assert all(item.branch_id == branch_id for item in waiting.pending_input_requests)

    bindings = tuple(
        {
            "schema_version": "research-input-binding.v1",
            "input_id": f"input:test:{index}",
            "request_id": item.request_id,
            "kind": str(item.kind),
            "response": {"answer": f"answer-{index}"},
            "state": "BOUND",
            "supplied_at": "2026-08-17T00:00:00Z",
        }
        for index, item in enumerate(waiting.pending_input_requests)
    )
    resumed = ResearchController(
        ScriptedProvider(
            [
                {
                    "summary": "Consumed both owner answers.",
                    "sources": [],
                    "claims": [],
                    "branch_proposals": [],
                    "gaps": [],
                    "coverage": [],
                    "stop_reason": "No novel useful next action remains.",
                }
            ]
        )
    ).execute(
        request(),
        "run-multi-followup-same-branch",
        checkpoint=waiting.to_dict(),
        input_bindings=bindings,
    )
    assert resumed.state == "COMPLETED"
    assert all(str(item.state) == "CONSUMED" for item in resumed.pending_input_requests)
    assert all(str(item.state) == "CONSUMED" for item in resumed.input_bindings)


def test_ambiguous_attempt_mints_fresh_session_on_retry() -> None:
    first = ResearchController(
        ScriptedProvider(
            [
                output(
                    gaps=[
                        {
                            "gap_id": "need-owner",
                            "claim_id": None,
                            "source_ids": [],
                            "cause": "Need owner answer.",
                            "exact_action": "Supply the missing fact.",
                            "decision_change": "Could resolve UNKNOWN.",
                            "actionable": True,
                        }
                    ]
                )
            ]
        )
    ).execute(request(), "run-fresh-session-after-ambiguous")
    assert first.state == "WAITING_FOR_INPUT"
    branch = first.branches[0]
    first_session = first.attempts[0].session_id
    pending = first.pending_input_requests[0]
    # Simulate a failed followup attempt left AMBIGUOUS on the branch.
    failed = DynamicAttempt(
        attempt_id=f"attempt:{branch.branch_id}:2",
        branch_id=branch.branch_id,
        session_id=first_session,
        worker_id=f"worker:{branch.branch_id}:2",
        status="AMBIGUOUS",
        started_at="2026-08-17T00:00:00Z",
        finished_at="2026-08-17T00:00:01Z",
        outcome={"code": "PROVIDER_INVOCATION_FAILED", "message": "session missing"},
    )
    first.attempts.append(failed)
    branch.status = "PENDING"
    branch.stop_reason = None
    binding = {
        "schema_version": "research-input-binding.v1",
        "input_id": "input:retry-after-ambiguous",
        "request_id": pending.request_id,
        "kind": str(pending.kind),
        "response": {"answer": "Owner fact."},
        "state": "BOUND",
        "supplied_at": "2026-08-17T00:00:02Z",
    }
    provider = ScriptedProvider(
        [
            {
                "summary": "Recovered with a fresh session.",
                "sources": [],
                "claims": [],
                "branch_proposals": [],
                "gaps": [],
                "coverage": [],
                "stop_reason": "No novel useful next action remains.",
            }
        ]
    )
    recovered = ResearchController(provider).execute(
        request(),
        "run-fresh-session-after-ambiguous",
        checkpoint=first.to_dict(),
        input_bindings=(binding,),
    )
    assert recovered.state == "COMPLETED"
    assert len(provider.invocations) == 1
    assert provider.invocations[0].resume is False
    assert provider.invocations[0].session_id != first_session


def test_batch_failure_preserves_successful_sibling_output() -> None:
    barrier = threading.Barrier(2, timeout=3)

    def worker(invocation: Any) -> Any:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[
                    source("a", "https://example.test/a"),
                    source("b", "https://example.test/b"),
                ],
                proposals=[proposal("a", ["a"]), proposal("b", ["b"])],
            )
        barrier.wait()
        if invocation.branch["objective"].startswith("Trace a"):
            return ProviderError("FETCH_403", "403 denied")
        return output(summary="successful sibling preserved")

    result = ResearchController(
        ScriptedProvider(worker),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(), "run-partial-batch")
    assert result.state == "BLOCKED"
    assert any(item["summary"] == "successful sibling preserved" for item in result.summaries)
    assert len(result.failed_branches) == 1


def test_causal_origin_ids_resolve_once_and_precede_branch_creation() -> None:
    result = ResearchController(
        ScriptedProvider(
            [
                output(
                    sources=[source("lead", "https://example.test/lead")],
                    proposals=[proposal("child", ["lead"])],
                ),
                output(),
            ]
        )
    ).execute(request(), "run-causal")
    ids = [event["event_id"] for event in result.journal_events]
    assert len(ids) == len(set(ids))
    positions = {value: index for index, value in enumerate(ids)}
    for branch in result.branches:
        assert branch.origin_event_id in positions
    child = result.branches[1]
    created = next(
        index
        for index, event in enumerate(result.journal_events)
        if event["event_type"] == "branch_created"
        and event["payload"]["branch_id"] == child.branch_id
    )
    assert positions[child.origin_event_id] < created


@pytest.mark.parametrize("mode", ["BATCH", "PANEL"])
def test_explicit_parallel_override_fails_if_frontier_never_materializes(mode: str) -> None:
    result = ResearchController(
        ScriptedProvider([output()]),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode=mode), f"run-unsatisfied-{mode.lower()}")
    assert result.state == "FAILED"
    assert result.error["code"] == "EXPLICIT_ROUTE_UNSATISFIED"
    assert result.completed_at is not None
    assert result.telemetry["provider_calls"] == 1


def test_blocked_terminal_has_timestamp_coverage_and_telemetry() -> None:
    result = ResearchController(
        ScriptedProvider([ProviderError("FETCH_403", "denied")])
    ).execute(request(), "run-blocked-terminal")
    assert result.state == "BLOCKED"
    assert result.completed_at is not None
    assert result.coverage_manifest["bounded_to"] == "provider_visible_result_set"
    assert result.telemetry["provider_calls"] == 0


def test_worker_local_ids_are_namespaced_and_same_content_dedupes(tmp_path: Path) -> None:
    quote = "One official fact."

    def worker(invocation: Any) -> Any:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[
                    source("a", "https://example.test/a"),
                    source("b", "https://mirror.test/b"),
                ],
                proposals=[proposal("a", ["a"]), proposal("b", ["b"])],
            )
        url = "https://example.test/a" if invocation.branch["objective"].startswith("Trace a") else "https://mirror.test/b"
        return {
            "output": output(
                sources=[
                    source(
                        "official",
                        url,
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("finding", "official", quote, quote)],
            ),
            "artifacts": [artifact("official", url, quote)],
        }

    result = ResearchController(
        ScriptedProvider(worker),
        RetentionStore(tmp_path),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(), "run-worker-local")
    material = [item for item in result.sources if item["kind"] == "material"]
    assert len(material) == 1
    assert set(material[0]["observed_urls"]) == {
        "https://example.test/a",
        "https://mirror.test/b",
    }
    assert len(result.claims) == 2
    assert len({item["claim_id"] for item in result.claims}) == 2


def test_same_url_changed_content_is_preserved_as_version_not_silent_alias(
    tmp_path: Path,
) -> None:
    url = "https://official.example.test/versioned"

    def worker(invocation: Any) -> Any:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[source("lead", url)],
                proposals=[proposal("first", ["lead"], capability="SOURCE_TRACE")],
            )
        if invocation.branch["capability"] == "SOURCE_TRACE":
            return {
                "output": output(
                    sources=[
                        source(
                            "official-v1",
                            url,
                            kind="material",
                            authority="primary_publisher",
                            scope="about_the_world",
                            access_state="retrieved",
                        ),
                        source("next", "https://official.example.test/version-lead"),
                    ],
                    proposals=[proposal("second", ["next"], capability="PRIMARY_DOC_ANALYSIS")],
                ),
                "artifacts": [artifact("official-v1", url, "Version one")],
            }
        return {
            "output": output(
                sources=[
                    source(
                        "official-v2",
                        url,
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
            "artifacts": [artifact("official-v2", url, "Version two")],
        }

    result = ResearchController(
        ScriptedProvider(worker), RetentionStore(tmp_path)
    ).execute(request(), "run-version-drift")
    versions = [item for item in result.sources if item.get("url") == url]
    assert len(versions) == 2
    assert versions[-1]["version_of_source_id"] == versions[0]["source_id"]
    assert versions[-1]["artifact_ref"]["sha256"] != versions[0]["artifact_ref"]["sha256"]
    assert any("changed retained content" in warning for warning in result.warnings)


def test_exact_quote_without_semantic_support_stays_unknown(tmp_path: Path) -> None:
    url = "https://example.test/official"
    quote = "The report describes a sample of ten."
    proposed = claim("overclaim", "official", "The treatment is effective.", quote)
    proposed.update(
        {
            "relation": "partial",
            "evidence_supports": False,
            "semantic_rationale": "The quote describes sample size, not effectiveness.",
        }
    )
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "official",
                                url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[proposed],
                    ),
                    "artifacts": [artifact("official", url, quote)],
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-semantic-gap")
    assert result.evidence[0]["citation"] is not None
    assert result.evidence[0]["source_says"] is True
    assert result.evidence[0]["evidence_supports"] is False
    assert result.evidence[0]["disposition"] == "unknown"


def test_secondary_source_cannot_close_world_claim(tmp_path: Path) -> None:
    url = "https://news.example.test/article"
    quote = "The article reports that the policy changed."
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "article",
                                url,
                                kind="material",
                                authority="secondary",
                                scope="about_source_content",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("world", "article", "The policy changed.", quote)],
                    ),
                    "artifacts": [artifact("article", url, quote)],
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-secondary-world")
    assert result.evidence[0]["citation"] is not None
    assert result.evidence[0]["disposition"] == "unknown"


def test_coverage_manifest_accounts_bounded_social_corpus_metadata() -> None:
    coverage = [
        {
            "item_id": "post-1",
            "state": "processed",
            "reason": "Public result was inspected.",
            "surface": "x",
            "scope_token": "query:policy",
            "url": "https://x.com/example/status/1",
            "observed_at": "2026-08-13",
            "origin_source_id": None,
            "origin_event_id": None,
        },
        {
            "item_id": "post-2",
            "state": "inaccessible",
            "reason": "Deleted.",
            "surface": "x",
            "scope_token": "query:policy",
            "url": "https://x.com/example/status/2",
            "observed_at": "2026-08-13",
            "origin_source_id": None,
            "origin_event_id": None,
        },
    ]
    result = ResearchController(ScriptedProvider([output(coverage=coverage)])).execute(
        request(social_scope="x:query:policy", time_window="2026-08-01/2026-08-13"),
        "run-social-coverage",
    )
    assert result.coverage_manifest["item_count"] == 2
    assert result.coverage_manifest["counts"]["processed"] == 1
    assert result.coverage_manifest["counts"]["inaccessible"] == 1
    assert result.coverage_manifest["completeness_claim"] is False


def test_child_claim_preserves_known_parent_claim_lineage(tmp_path: Path) -> None:
    lead_url = "https://example.test/lead"
    quote = "The official appendix defines the narrower condition."
    principal_claim = claim("root", "lead", "The policy has defined conditions.", None)
    principal_claim.update(
        {
            "relation": "not_observed",
            "semantic_rationale": "The lead creates an atomic root question but does not decide it.",
        }
    )
    principal = output(
        sources=[source("lead", lead_url)],
        claims=[principal_claim],
        proposals=[proposal("analyze", ["lead"], root_claim_id="root")],
    )
    root_id = "claim:attempt:branch:principal:1:root"
    child_claim = claim(
        "narrow-condition",
        "official",
        "The condition applies only to registered entities.",
        quote,
    )
    child_claim["parent_claim_id"] = root_id
    child = {
        "output": output(
            sources=[
                source(
                    "official",
                    lead_url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[child_claim],
        ),
        "artifacts": [artifact("official", lead_url, quote)],
    }
    result = ResearchController(
        ScriptedProvider([principal, child]), RetentionStore(tmp_path)
    ).execute(request(), "run-child-claim")
    assert result.state == "COMPLETED"
    child_record = next(
        item for item in result.claims if item["text"].startswith("The condition applies")
    )
    assert child_record["parent_claim_id"] == root_id
    assert "claim:claim:" not in child_record["parent_claim_id"]


def test_rooted_branch_novel_root_claim_keeps_its_own_identity(tmp_path: Path) -> None:
    """AUTO premiere regression (rs_01M0TABH9SH2D2CJ4SZADP326H).

    A branch grown from a worker proposal carries the parent's claim as its
    root. When the worker fills the root slot with a *different* assertion,
    that finding must keep its own attempt-scoped identity instead of
    inheriting the root claim's id and killing the run on CLAIM_ID_COLLISION.
    """

    lead = "https://official.example.test/grounding"
    root_text = "Identifier-level grounding reduces summarisation errors."
    novel_text = "No public discussion trail exists for the grounding tool."
    quote = "The appendix records no public discussion of the tool."
    root_proposal = claim("root", "lead", root_text, None)
    root_proposal.update(
        {
            "relation": "not_observed",
            "semantic_rationale": "Atomic root claim awaits adjudication.",
        }
    )
    principal = output(
        sources=[source("lead", lead)],
        claims=[root_proposal],
        proposals=[proposal("trace", ["lead"], root_claim_id="root")],
    )
    worker = {
        "output": output(
            sources=[
                source(
                    "official",
                    lead,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim("c10_grounding_works", "official", novel_text, quote)],
        ),
        "artifacts": [artifact("official", lead, quote)],
    }
    result = ResearchController(
        ScriptedProvider([principal, worker]), RetentionStore(tmp_path)
    ).execute(request(), "run-novel-root-claim")

    assert result.state == "COMPLETED"
    root_id = "claim:attempt:branch:principal:1:root"
    by_id = {item["claim_id"]: item for item in result.claims}
    # The root claim survives with its own text; the worker did not overwrite it.
    assert by_id[root_id]["text"] == root_text
    novel = next(item for item in result.claims if item["text"] == novel_text)
    assert novel["claim_id"] != root_id
    # Namespaced under the branch the controller grew, not the principal's.
    assert novel["claim_id"].startswith("claim:attempt:branch:worker-branch")
    # Nothing was dropped, and the lineage still points at the root it explored.
    assert novel["parent_claim_id"] == root_id
    assert any(root_id in warning for warning in result.warnings)


def test_auto_isolates_ambiguous_root_claim_and_preserves_sibling(
    tmp_path: Path,
) -> None:
    """A rooted AUTO child that emits two parentless claims fails alone.

    Same isolation CLIENT_SELECTED already applies to merge errors: the
    extra root-level claim stays an error of that branch; siblings and
    the run survive. Live miss: rs_01M0WA9BQPP9CBRD3211MTBGD0 died
    fail-closed on AMBIGUOUS_ROOT_CLAIM_ADJUDICATION.
    """

    lead_a = "https://official.example.test/lead-a"
    lead_b = "https://official.example.test/lead-b"
    quote = "The appendix names the retrieved primary."
    root_proposal = claim("root", "a", "Root claim awaiting adjudication.", None)
    root_proposal.update(
        {
            "relation": "not_observed",
            "semantic_rationale": "Atomic root claim awaits adjudication.",
        }
    )
    principal = output(
        sources=[source("a", lead_a), source("b", lead_b)],
        claims=[root_proposal],
        proposals=[
            proposal("a", ["a"], root_claim_id="root"),
            proposal("b", ["b"], root_claim_id="root"),
        ],
    )

    def worker(invocation: Any) -> Any:
        objective = invocation.branch["objective"]
        if invocation.branch["branch_id"] == "branch:principal":
            return principal
        if objective.startswith("Trace a"):
            return output(
                claims=[
                    claim("c1", None, "First parentless root-level claim.", None),
                    claim("c2", None, "Second parentless root-level claim.", None),
                ]
            )
        return {
            "output": output(
                sources=[
                    source(
                        "official",
                        lead_b,
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
            "artifacts": [artifact("official", lead_b, quote)],
        }

    result = ResearchController(
        ScriptedProvider(worker), RetentionStore(tmp_path)
    ).execute(request(), "run-auto-isolate-ambiguous-root")

    assert result.state == "COMPLETED"
    assert result.stop_reason != "Host validation failed closed."
    assert len(result.failed_branches) == 1
    assert result.failed_branches[0]["code"] == "AMBIGUOUS_ROOT_CLAIM_ADJUDICATION"
    blocked = next(
        attempt
        for attempt in result.attempts
        if attempt.attempt_id == result.failed_branches[0]["attempt_id"]
    )
    assert blocked.status == "COMPLETED"
    assert blocked.outcome["staged"] is False
    assert blocked.outcome["merge_error"]["code"] == "AMBIGUOUS_ROOT_CLAIM_ADJUDICATION"
    assert any(item["url"] == lead_b for item in result.sources)
    extra_roots = [
        item
        for item in result.claims
        if item["text"] == "Second parentless root-level claim."
    ]
    assert extra_roots == []


def test_branch_with_zero_new_ledger_sources_does_not_spawn_children() -> None:
    """A branch that closes with 0 new ledger sources does not grow daughters.

    First owner-authorized anti-loop observation from
    rs_01M0WA9BQPP9CBRD3211MTBGD0 (6 of 9 branches closed empty). No other
    threshold is implied.
    """

    lead = "https://official.example.test/known-lead"
    result = ResearchController(
        ScriptedProvider(
            [
                output(
                    sources=[source("lead", lead)],
                    proposals=[proposal("child", ["lead"])],
                ),
                {
                    "output": output(
                        proposals=[
                            proposal(
                                "grandchild",
                                [],
                                capability="PRIMARY_DOC_ANALYSIS",
                                why="Different capability after an empty close.",
                            )
                        ]
                    ),
                    "tool_names": ["WebSearch"],
                },
            ]
        )
    ).execute(request(), "run-zero-source-no-spawn")

    assert result.state == "COMPLETED"
    child_ids = [
        branch.branch_id
        for branch in result.branches
        if branch.parent_branch_id == "branch:principal"
    ]
    assert len(child_ids) == 1
    assert not any(
        branch.parent_branch_id == child_ids[0] for branch in result.branches
    )


def test_dynamic_branch_retries_initial_phase_empty_before_blocking(
    tmp_path: Path,
) -> None:
    """A branch born from a worker proposal gets the same second turn a
    roster member gets; one empty turn is a stumble, not a verdict."""

    lead = "https://official.example.test/retry"
    quote = "The official register records two qualifying conditions."
    root_id = "claim:attempt:branch:principal:1:root"
    root_proposal = claim("root", "lead", "The register defines the condition.", None)
    root_proposal.update(
        {
            "relation": "not_observed",
            "semantic_rationale": "Atomic root claim awaits adjudication.",
        }
    )
    principal = output(
        sources=[source("lead", lead)],
        claims=[root_proposal],
        proposals=[proposal("trace", ["lead"])],
    )
    finding = claim("finding", "official", "The register lists two conditions.", quote)
    finding["parent_claim_id"] = root_id
    retried = {
        "output": output(
            sources=[
                source(
                    "official",
                    lead,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[finding],
        ),
        "artifacts": [artifact("official", lead, quote)],
    }
    hollow = {"output": output(stop_reason="in_progress")}
    result = ResearchController(
        ScriptedProvider([principal, hollow, retried]), RetentionStore(tmp_path)
    ).execute(request(), "run-auto-empty-retry")

    assert result.state == "COMPLETED"
    assert not any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    child = next(
        branch
        for branch in result.branches
        if branch.parent_branch_id == "branch:principal"
    )
    attempts = [
        attempt for attempt in result.attempts if attempt.branch_id == child.branch_id
    ]
    assert [attempt.status for attempt in attempts] == ["FAILED", "COMPLETED"]
    assert attempts[1].retry_of_attempt_id == attempts[0].attempt_id
    assert any(item["text"] == "The register lists two conditions." for item in result.claims)


def test_actionable_gap_claim_without_gaps_row_mints_followup_and_compiles(
    tmp_path: Path,
) -> None:
    """AUTO premiere regression: a worker can mark a claim actionable_gap
    without emitting a matching gaps row. The controller must mint the
    follow-up from the claim's own exact_gap so the frozen contract
    compiles instead of refusing followup_missing.
    """

    lead = "https://official.example.test/gap"
    gap_text = "The register does not publish the inclusion rule."
    principal = output(
        sources=[source("lead", lead)],
        claims=[claim("gap", "lead", gap_text, None, actionable_gap=True)],
    )
    result = ResearchController(
        ScriptedProvider([principal]), RetentionStore(tmp_path)
    ).execute(request(), "run-claim-gap-followup")

    assert result.state == "COMPLETED"
    claim_id = next(item["claim_id"] for item in result.claims if item["text"] == gap_text)
    packets = [row for row in result.evidence if row["claim_id"] == claim_id]
    assert packets
    assert all(row["disposition"] == "followup_required" for row in packets)
    followup = next(item for item in result.followups if item["claim_id"] == claim_id)
    assert followup["state"] == "requested"
    assert "Exact retained support is missing." in followup["gap"]
    assert any(
        "follow-up" in warning and claim_id in warning for warning in result.warnings
    )
    contract = compile_shared_contract(result, artifact_root=tmp_path)
    assert contract.receipt["ok"] is True


def test_panel_adjudicates_same_root_claim_and_compiler_uses_latest_revision(
    tmp_path: Path,
) -> None:
    lead_a = "https://official.example.test/support"
    lead_b = "https://official.example.test/limit"
    root_text = "The intervention improves the measured outcome."
    support_quote = "The preregistered primary outcome improved significantly."
    limit_quote = "The confirmatory replication found no measurable improvement."
    root_proposal = claim("root", "support-lead", root_text, None)
    root_proposal.update(
        {
            "relation": "not_observed",
            "semantic_rationale": "Atomic root claim awaits panel adjudication.",
        }
    )
    principal = output(
        sources=[source("support-lead", lead_a), source("limit-lead", lead_b)],
        claims=[root_proposal],
        proposals=[
            proposal(
                "methods",
                ["support-lead"],
                capability="SCIENTIFIC_METHOD",
                why="Method validity is non-substitutable.",
                root_claim_id="root",
            ),
            proposal(
                "adversarial",
                ["limit-lead"],
                capability="ADVERSARIAL_CHECK",
                why="Contradictory replication search is non-substitutable.",
                root_claim_id="root",
            ),
        ],
    )

    def worker(invocation: Any) -> Any:
        if invocation.branch["branch_id"] == "branch:principal":
            return principal
        if invocation.branch["capability"] == "SCIENTIFIC_METHOD":
            return {
                "output": output(
                    sources=[
                        source(
                            "official",
                            lead_a,
                            kind="material",
                            authority="primary_repository",
                            scope="about_the_world",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("finding", "official", root_text, support_quote)],
                ),
                "artifacts": [artifact("official", lead_a, support_quote)],
            }
        return {
            "output": output(
                sources=[
                    source(
                        "official",
                        lead_b,
                        kind="contradictory",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                claims=[
                    claim(
                        "finding",
                        "official",
                        root_text,
                        limit_quote,
                        relation="contradicts",
                    )
                ],
            ),
            "artifacts": [artifact("official", lead_b, limit_quote)],
        }

    result = ResearchController(
        ScriptedProvider(worker),
        RetentionStore(tmp_path),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(), "run-panel-root")
    assert result.state == "COMPLETED"
    assert result.route_mode == "PANEL"
    root_id = result.claims[0]["claim_id"]
    root_evidence = [item for item in result.evidence if item["claim_id"] == root_id]
    assert {item["evidence_relation"] for item in root_evidence} >= {
        "supports",
        "contradicts",
    }
    assert len({item["evidence_id"] for item in root_evidence}) == len(root_evidence)
    revisions = [item for item in result.ledger_revisions if item["claim_id"] == root_id]
    assert len(revisions) >= 3
    assert revisions[-1]["disposition"] == "unknown"
    for previous, current in zip(revisions, revisions[1:]):
        assert current["previous_event_id"] == previous["event_id"]
        assert current["previous_event_hash"] == previous["event_hash"]
    contract = compile_shared_contract(result, artifact_root=tmp_path)
    synthesis = next(
        item for item in contract.document["synthesis"]["claims"] if item["claim_id"] == root_id
    )
    assert synthesis["disposition"] == "unknown"
    assert contract.document["synthesis"]["ledger_event_ids"] == [revisions[-1]["event_id"]]
    assert len(contract.document["audit"]["adapters"]) == 1
    generic_members = [
        item
        for item in contract.document["router_decision"]["composition"]
        if item["parent_lane_id"] is not None
    ]
    assert {item["kind"] for item in generic_members} == {"scout"}
    generic_lanes = [
        item for item in contract.document["lane_exchanges"] if item["parent_lane_id"] is not None
    ]
    assert {item["exchange_kind"] for item in generic_lanes} == {"scout"}
    assert all("Generic PANEL lane" in item["response"]["warnings"][0] for item in generic_lanes)
    assert any("without profile_ref" in item for item in contract.document["audit"]["warnings"])

    profiled_attempt = next(
        item
        for item in result.attempts
        if item.branch_id != "branch:principal"
        and next(
            branch.capability
            for branch in result.branches
            if branch.branch_id == item.branch_id
        )
        == "SCIENTIFIC_METHOD"
    )
    snapshot = qualified_profile()
    profiled_attempt.role = "professional"
    profiled_attempt.profile_ref = FakeProfileSelection(snapshot).profile_ref(
        "Qualified method fixture for compiler provenance."
    )
    profile_paths = {
        "snapshot_artifact": "profiles/compiler-profile.json",
        "selection_artifact": "runtime/profile-selections/compiler-selection.json",
    }
    profile_artifacts: dict[str, dict[str, str]] = {}
    for name, relative_path in profile_paths.items():
        payload = (name + "\n").encode()
        target = tmp_path / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        profile_artifacts[name] = {
            "relative_path": relative_path,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    result.profile_selections.append(
        {
            "attempt_id": profiled_attempt.attempt_id,
            "branch_id": profiled_attempt.branch_id,
            "profile_ref": profiled_attempt.profile_ref,
            "specialist_method": {},
            **profile_artifacts,
        }
    )
    profiled_contract = compile_shared_contract(result, artifact_root=tmp_path)
    profiled_member = next(
        item
        for item in profiled_contract.document["router_decision"]["composition"]
        if item["lane_id"] == profiled_attempt.branch_id
    )
    assert profiled_member["kind"] == "professional"
    assert set(profile_paths.values()) <= {
        item["path"] for item in profiled_contract.document["audit"]["input_artifacts"]
    }


def test_three_branch_batch_keeps_executed_topology_after_single_tail_wave() -> None:
    def worker(invocation: Any) -> dict[str, Any]:
        if invocation.branch["branch_id"] == "branch:principal":
            return output(
                sources=[
                    source("a", "https://example.test/a"),
                    source("b", "https://example.test/b"),
                    source("c", "https://example.test/c"),
                ],
                proposals=[
                    proposal("a", ["a"]),
                    proposal("b", ["b"]),
                    proposal("c", ["c"]),
                ],
            )
        return output(summary=invocation.branch["branch_id"])

    result = ResearchController(
        ScriptedProvider(worker),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(), "run-batch-tail")
    assert result.state == "COMPLETED"
    assert result.executed_topology == "BATCH"
    assert result.route_mode == "BATCH"
    child_attempts = [item for item in result.attempts if item.branch_id != "branch:principal"]
    assert len(child_attempts) == 3
    assert all(item.topology_mode == "BATCH" for item in child_attempts)
    assert any(item["mode"] == "BATCH" for item in result.route_decisions)


def test_controller_route_decision_matches_canonical_router_on_same_frontier() -> None:
    branches = [
        DynamicBranch(
            branch_id="branch:a",
            parent_branch_id="branch:principal",
            capability="SOURCE_TRACE",
            objective="Trace A",
            source_ids=("source:a",),
            idempotency_key="branch-key:a",
        ),
        DynamicBranch(
            branch_id="branch:b",
            parent_branch_id="branch:principal",
            capability="SOURCE_TRACE",
            objective="Trace B",
            source_ids=("source:b",),
            idempotency_key="branch-key:b",
        ),
    ]
    result = ControllerResult(
        run_id="run-route-equality",
        request=request(),
        branches=branches,
    )
    controller = ResearchController(
        ScriptedProvider([]),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    )
    controller._active_result = result
    controller._update_route(result)
    canonical = choose_route(
        [EvidenceBranch(**{key: value for key, value in branch.to_dict().items() if key != "schema_version"}) for branch in branches],
        "AUTO",
    )
    assert result.route_mode == canonical.mode.value == "BATCH"
    assert result.route_decisions[-1]["branch_ids"] == list(canonical.branch_ids)


def _panel_bootstrap() -> dict[str, Any]:
    return output(
        sources=[
            source("study", "https://example.test/study"),
            source("dataset", "https://example.test/dataset"),
        ],
        proposals=[
            proposal(
                "methods",
                ["study"],
                capability="SCIENTIFIC_METHOD",
                why="Study-design review cannot be replaced by numerical recomputation.",
            ),
            proposal(
                "quant",
                ["dataset"],
                capability="QUANTITATIVE_ANALYSIS",
                why="Numerical recomputation cannot be replaced by study-design review.",
            ),
        ],
    )


def test_panel_selects_and_prompt_binds_only_compatible_qualified_profile() -> None:
    registry = FakeProfileRegistry({"SCIENTIFIC_METHOD": qualified_profile()})
    provider = ScriptedProvider([_panel_bootstrap(), output(), output()])
    result = ResearchController(
        provider,
        profile_registry=registry,
        profile_selection_sink=profile_sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        request(
            question="Does this scientific study establish causality?",
            deliverable="A study-method and quantitative assessment.",
        ),
        "run-qualified-panel",
    )

    assert result.state == "COMPLETED"
    children = [attempt for attempt in result.attempts if attempt.branch_id != "branch:principal"]
    professional = next(item for item in children if item.role == "professional")
    generic = next(item for item in children if item.role == "panel")
    assert professional.profile_ref is not None
    assert "qualification_state" not in professional.profile_ref
    assert generic.profile_ref is None
    assert len(result.profile_selections) == 1
    assert result.profile_selections[0]["attempt_id"] == professional.attempt_id
    assert validate_branch_attempt(professional.to_dict()).role == "professional"
    profile_invocation = next(
        item for item in provider.invocations if item.attempt_id == professional.attempt_id
    )
    generic_invocation = next(
        item for item in provider.invocations if item.attempt_id == generic.attempt_id
    )
    assert profile_invocation.specialist_method == result.profile_selections[0][
        "specialist_method"
    ]
    assert profile_invocation.specialist_method_sha256 == professional.profile_ref[
        "content_sha256"
    ]
    assert generic_invocation.specialist_method is None
    assert registry.calls[0]["allowed_states"] is None
    assert set(registry.calls[0]["required_tools"]) == {
        "WebSearch",
        "WebFetch",
        "XSearch",
    }
    assert "scientific study" in registry.calls[0]["domain"]


def test_controller_uses_persisted_profile_registry_contract(tmp_path: Path) -> None:
    registry = ProfileRegistry(tmp_path / "registry")
    qualify_candidate(registry, candidate_profile())
    provider = ScriptedProvider([_panel_bootstrap(), output(), output()])
    result = ResearchController(
        provider,
        profile_registry=registry,
        profile_selection_sink=profile_sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        request(question="Assess this scientific study and its causal method."),
        "run-real-profile-registry",
    )
    assert result.state == "COMPLETED"
    professionals = [attempt for attempt in result.attempts if attempt.role == "professional"]
    assert len(professionals) == 1
    assert professionals[0].profile_ref["profile_id"] == "systematic-reviewer"


def test_rooted_panel_passes_proven_available_input_to_profile_registry(
    tmp_path: Path,
) -> None:
    registry = ProfileRegistry(tmp_path / "registry")
    qualify_candidate(
        registry,
        candidate_profile(required_inputs=["root claim"]),
    )
    bootstrap = _panel_bootstrap()
    bootstrap["claims"] = [
        claim(
            "root",
            None,
            "The study's causal claim requires specialist adjudication.",
            None,
            relation="insufficient",
            actionable_gap=True,
        )
    ]
    bootstrap["branch_proposals"][0]["root_claim_id"] = "root"
    provider = ScriptedProvider([bootstrap, output(), output()])
    result = ResearchController(
        provider,
        profile_registry=registry,
        profile_selection_sink=profile_sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        request(question="Assess this scientific study's causal claim and quantitative result."),
        "run-root-input-profile",
    )

    assert result.state == "COMPLETED"
    professional = next(attempt for attempt in result.attempts if attempt.role == "professional")
    branch = next(item for item in result.branches if item.branch_id == professional.branch_id)
    assert branch.root_claim_id is not None
    assert any(item["claim_id"] == branch.root_claim_id for item in result.claims)
    invocation = next(
        item for item in provider.invocations if item.attempt_id == professional.attempt_id
    )
    assert invocation.specialist_method is not None


@pytest.mark.parametrize("failure", ["capability", "inputs", "archive_missing"])
def test_professional_panel_profile_mismatch_fails_closed(failure: str) -> None:
    if failure == "capability":
        registry = FakeProfileRegistry(
            {"SCIENTIFIC_METHOD": qualified_profile(capability="QUANTITATIVE_ANALYSIS")}
        )
        sink = profile_sink
        expected = "SPECIALIST_PROFILE_CAPABILITY_MISMATCH"
    elif failure == "inputs":
        registry = FakeProfileRegistry(
            {"SCIENTIFIC_METHOD": qualified_profile(required_inputs=["root claim"])}
        )
        sink = profile_sink
        expected = "SPECIALIST_PROFILE_INPUT_MISMATCH"
    else:
        registry = FakeProfileRegistry({"SCIENTIFIC_METHOD": qualified_profile()})
        sink = None
        expected = "SPECIALIST_PROFILE_ARCHIVE_REQUIRED"
    result = ResearchController(
        ScriptedProvider([_panel_bootstrap()]),
        profile_registry=registry,
        profile_selection_sink=sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode="PANEL"), f"run-profile-fail-{failure}")
    assert result.state == "FAILED"
    assert result.error is not None
    assert result.error["code"] == expected
    assert len(result.attempts) == 1  # only the unprofiled bootstrap was invoked


def test_panel_without_qualified_profile_stays_explicitly_generic() -> None:
    registry = FakeProfileRegistry({})
    provider = ScriptedProvider([_panel_bootstrap(), output(), output()])
    result = ResearchController(
        provider,
        profile_registry=registry,
        profile_selection_sink=profile_sink,
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(), "run-generic-panel")
    assert result.state == "COMPLETED"
    children = [attempt for attempt in result.attempts if attempt.branch_id != "branch:principal"]
    assert {item.role for item in children} == {"panel"}
    assert all(item.profile_ref is None for item in children)
    assert result.profile_selections == []
    assert all(
        invocation.specialist_method is None
        for invocation in provider.invocations
        if invocation.branch["parent_branch_id"] is not None
    )


def test_non_utf8_html_artifact_is_skipped_and_run_completes(tmp_path: Path) -> None:
    official_url = "https://docs.example.test/policy"
    latin_url = "https://docs.example.test/latin-page"
    quote = "The official policy requires exact retained evidence."
    latin_bytes = "<html><body>Stra\xdfe und Caf\xe9</body></html>".encode("latin-1")
    payload = {
        "output": output(
            sources=[
                source(
                    "official",
                    official_url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                ),
                source(
                    "latin",
                    latin_url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                ),
            ],
            claims=[claim("policy", "official", quote, quote)],
        ),
        "artifacts": [
            artifact("official", official_url, quote),
            ProviderArtifact(
                source_id="latin",
                url=latin_url,
                media_type="text/html",
                raw_bytes=latin_bytes,
                payload_kind="host_http_response",
                raw_http_response_verified=True,
            ),
        ],
    }
    result = ResearchController(
        ScriptedProvider([payload]),
        RetentionStore(tmp_path),
    ).execute(request(), "run-latin1-skip")
    assert result.state == "COMPLETED"
    assert any("UNSUPPORTED_ENCODING" in warning for warning in result.warnings)
    assert all(attempt.status == "COMPLETED" and attempt.outcome for attempt in result.attempts)
    retained_ids = {item["source_id"] for item in result.retained_artifacts}
    assert any(item.endswith(":official") or "official" in item for item in retained_ids)
    assert not any(item.endswith(":latin") or item.endswith("/latin") for item in retained_ids)


def test_terminalize_incomplete_attempts_repairs_completed_without_outcome() -> None:
    result = ControllerResult(
        run_id="run-repair",
        request=request(),
        attempts=[
            DynamicAttempt(
                attempt_id="attempt:1",
                branch_id="branch:1",
                session_id="session-1",
                status="COMPLETED",
                finished_at="2026-08-17T00:00:00Z",
                outcome=None,
            ),
            DynamicAttempt(
                attempt_id="attempt:2",
                branch_id="branch:2",
                session_id="session-2",
                status="RUNNING",
            ),
        ],
        completed_at="2026-08-17T00:00:01Z",
    )
    ResearchController(ScriptedProvider([]))._terminalize_incomplete_attempts(
        result, code="UNSUPPORTED_ENCODING", message="HTML must be UTF-8"
    )
    assert all(attempt.status == "FAILED" for attempt in result.attempts)
    assert all(attempt.finished_at and attempt.outcome for attempt in result.attempts)
    for attempt in result.attempts:
        validate_branch_attempt(attempt.to_dict())
