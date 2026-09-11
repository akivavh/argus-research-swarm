"""Issue #114: optional adversarial verification wave. RED then GREEN."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from research_swarm.adversarial_verification import (
    SAMPLE_ALGORITHM,
    attach_verification_classes,
    chunk_batches,
    map_verdicts,
    pack_batch_objective,
    sample_propositions,
    survival_block,
    verdict_notes,
)
from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.controller import ResearchController
from research_swarm.eval_gate import METRIC_KEYS, survival_from_receipt
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    ProviderError,
    ProviderInvocation,
    ScriptedProvider,
    WORKER_OUTPUT_SCHEMA,
)
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from research_swarm.tool_policy import TOOL_POLICY_VIOLATION
from tests.test_client_selected_controller import (
    _member_from_snapshot,
    _seal_controller_result,
)
from tests.test_dynamic_controller import (
    artifact,
    claim,
    output,
    profile_sink,
    request,
    source,
)
from tests.test_specialist_profiles import profile as candidate_profile


def _lookup(snapshots: dict[tuple[str, str], dict[str, Any]]):
    def lookup(profile_id: str, version: str, content_sha256: str) -> dict[str, Any]:
        snapshot = snapshots[(profile_id, version)]
        assert snapshot["content_sha256"] == content_sha256
        return snapshot

    return lookup


def _verifier_pin(snapshot: dict[str, Any]) -> dict[str, str]:
    return {
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
    }


def _adversarial_block(snapshot: dict[str, Any], **changes: Any) -> dict[str, Any]:
    block = {
        "mode": "adversarial",
        "sample": {"max_claims": 4},
        "budget": {"max_attempts": 2, "max_claims_per_attempt": 2},
        **_verifier_pin(snapshot),
    }
    block.update(changes)
    return block


def _six_claims_envelope() -> dict[str, Any]:
    sources = []
    claims = []
    artifacts = []
    for index in range(6):
        source_id = f"s{index}"
        url = f"https://example.test/item-{index}"
        quote = f"Official fact number {index} stands."
        sources.append(
            source(
                source_id,
                url,
                kind="material",
                authority="primary_publisher",
                scope="about_the_world",
                access_state="retrieved",
            )
        )
        claims.append(claim(f"c{index}", source_id, quote, quote))
        artifacts.append(artifact(source_id, url, quote))
    return {
        "output": output(sources=sources, claims=claims),
        "artifacts": artifacts,
        "num_turns": 2,
    }


def _claim_ids_from_objective(objective: str) -> list[str]:
    ids: list[str] = []
    for line in objective.splitlines():
        if line.startswith("CLAIM "):
            token = line.split(" ", 1)[1].strip()
            if token:
                ids.append(token)
    return ids


def _script_lens_then_verifiers(
    lens_envelope: dict[str, Any],
    *,
    cycle: list[tuple[str, str]] | None = None,
    fail_verifier: bool = False,
):
    sequence = cycle or [
        ("confirmed", "Quote matches the cited page."),
        ("refuted", "Primary page contradicts the claim."),
        ("unverifiable", "No independent source located."),
        ("confirmed", "Second source repeats the fact."),
    ]

    def _next(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if branch_id.startswith("branch:roster:"):
            return lens_envelope
        if fail_verifier:
            raise ProviderError(TOOL_POLICY_VIOLATION, "WebFetch denied for verifier")
        ids = _claim_ids_from_objective(str(invocation.branch.get("objective") or ""))
        results = []
        sources = []
        artifacts = []
        for index, claim_id in enumerate(ids):
            verdict, reason = sequence[index % len(sequence)]
            source_ids: list[str] = []
            if verdict in {"confirmed", "refuted"}:
                source_id = f"v-{index}"
                url = f"https://example.test/verify-{index}"
                sources.append(
                    source(
                        source_id,
                        url,
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                )
                artifacts.append(artifact(source_id, url, reason))
                source_ids = [source_id]
            results.append(
                {
                    "claim_id": claim_id,
                    "verdict": verdict,
                    "reason": reason,
                    "source_ids": source_ids,
                }
            )
        return {
            "output": output(
                sources=sources,
                claims=[],
                verification_results=results,
            ),
            "artifacts": artifacts,
            "num_turns": 2,
        }

    return _next


def _single_roster(snapshot: dict[str, Any], *, roster_id: str) -> dict[str, Any]:
    return build_roster(
        roster_id=roster_id,
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(snapshot, member_id="principal")],
        selection_reason="Offline SINGLE roster for adversarial verification.",
    )


def _execute(
    tmp_path: Path,
    *,
    run_id: str,
    payload: dict[str, Any],
    script,
    lens: dict[str, Any] | None = None,
    verifier: dict[str, Any] | None = None,
):
    discovery = lens or candidate_profile(
        profile_id="fixture-114-lens",
        capability="DISCOVERY",
    )
    critic = verifier or candidate_profile(
        profile_id="fixture-114-verifier",
        capability="ADVERSARIAL_CHECK",
    )
    lookup_map = {
        (discovery["profile_id"], discovery["version"]): discovery,
        (critic["profile_id"], critic["version"]): critic,
    }
    provider = ScriptedProvider(script)
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(lookup_map),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        payload,
        run_id,
        roster=_single_roster(discovery, roster_id=f"offline-{run_id}"),
    )
    return result, provider, discovery, critic


def _verification_attempts(result) -> list[Any]:
    return [
        attempt
        for attempt in result.attempts
        if str(attempt.branch_id).startswith("branch:verification:")
    ]


def _support_packet(claim_id: str, source_id: str, quote: str = "quoted") -> dict[str, Any]:
    return {
        "claim_id": claim_id,
        "source_id": source_id,
        "evidence_relation": "supports",
        "retrieved": True,
        "disposition": "adopt",
        "quote": quote,
        "citation": {
            "source_id": source_id,
            "artifact_sha256": "b" * 64,
            "quote": quote,
        },
    }


def test_survival_reports_only_web_from_evidence_not_claim_stamp() -> None:
    claims = [
        {
            "claim_id": "claim:web",
            "text": "The official page states the patch.",
            "claim_type": "material",
        }
    ]
    sources = [
        {
            "source_id": "source:page",
            "url": "https://example.com/downloads",
            "access_state": "retrieved",
            "kind": "material",
        }
    ]
    evidence = [_support_packet("claim:web", "source:page", "Python 3.13.15")]
    sampled = sample_propositions(claims, evidence, sources=sources, max_claims=1)
    assert sampled["selected"][0].get("verification_class") == "only_web"
    verdicts = map_verdicts(
        sampled["selected"],
        results_by_claim={
            "claim:web": {
                "claim_id": "claim:web",
                "verdict": "confirmed",
                "reason": "Official downloads page quotes 3.13.15.",
                "source_ids": ["src-1"],
            }
        },
        known_source_ids=["src-1"],
    )
    assert verdicts[0]["verdict"] == "confirmed"
    attached = attach_verification_classes(
        verdicts, evidence=evidence, sources=sources
    )
    assert attached[0]["verdict"] == "confirmed"
    assert attached[0]["verification_class"] == "only_web"
    block = survival_block(attached, retained=1)
    assert block["by_verification_class"]["only_web"]["sampled"] == 1
    assert block["by_verification_class"]["only_web"]["confirmed"] == 1
    assert block["by_verification_class"]["only_web"]["rate"] == 1.0
    assert block["by_verification_class"]["only_x"]["rate"] == "not_measured"
    assert block["by_verification_class"]["x_verified_web"]["rate"] == "not_measured"


def test_scripted_x_classes_do_not_become_verdicts() -> None:
    claims = [
        {"claim_id": "claim:x", "text": "Heard on X.", "claim_type": "material"},
        {
            "claim_id": "claim:xv",
            "text": "X lead verified on the web.",
            "claim_type": "material",
        },
    ]
    sources = [
        {
            "source_id": "source:x",
            "url": "https://x.com/a/status/1",
            "access_state": "observed",
            "kind": "signal",
        },
        {
            "source_id": "source:web",
            "url": "https://example.com/doc",
            "access_state": "retrieved",
            "kind": "material",
            "discovered_via": "source:x",
        },
    ]
    evidence = [
        {
            "claim_id": "claim:x",
            "source_id": "source:x",
            "evidence_relation": "supports",
            "retrieved": False,
            "disposition": "unknown",
        },
        _support_packet("claim:xv", "source:web"),
        {
            "claim_id": "claim:xv",
            "source_id": "source:x",
            "evidence_relation": "supports",
            "retrieved": False,
            "disposition": "unknown",
        },
    ]
    sampled = sample_propositions(claims, evidence, sources=sources, max_claims=2)
    by_id = {row["claim_id"]: row["verification_class"] for row in sampled["selected"]}
    assert by_id["claim:x"] == "only_x"
    assert by_id["claim:xv"] == "x_verified_web"
    verdicts = map_verdicts(
        sampled["selected"],
        results_by_claim={
            "claim:x": {
                "claim_id": "claim:x",
                "verdict": "refuted",
                "reason": "No official page matches the post.",
                "source_ids": ["src-w"],
            },
            "claim:xv": {
                "claim_id": "claim:xv",
                "verdict": "confirmed",
                "reason": "Official page restates the fact.",
                "source_ids": ["src-w"],
            },
        },
        known_source_ids=["src-w"],
    )
    attached = attach_verification_classes(
        verdicts, evidence=evidence, sources=sources
    )
    assert attached[0]["verdict"] == "refuted"
    assert attached[0]["verification_class"] == "only_x"
    assert attached[1]["verdict"] == "confirmed"
    assert attached[1]["verification_class"] == "x_verified_web"
    block = survival_block(attached, retained=2)
    assert block["by_verification_class"]["only_x"]["refuted"] == 1
    assert block["by_verification_class"]["x_verified_web"]["confirmed"] == 1
    assert block["by_verification_class"]["only_web"]["rate"] == "not_measured"


def test_overlay_uses_bound_evidence_when_claim_has_no_quote() -> None:
    claims = [
        {
            "claim_id": "claim:alpha",
            "text": "Python 3.13.7 is the current 3.13 patch.",
            "claim_type": "material",
            "temporal_scope": "current_snapshot",
        }
    ]
    evidence = [
        {
            "claim_id": "claim:alpha",
            "source_id": "source:official",
            "quote": "Python 3.13.7",
            "disposition": "adopt",
            "retrieved": True,
        }
    ]
    sampled = sample_propositions(claims, evidence, max_claims=1)
    row = sampled["selected"][0]
    assert row["quote"] == "Python 3.13.7"
    assert "source:official" in row["source_ids"]
    packed = pack_batch_objective(sampled["selected"])
    assert "QUOTE Python 3.13.7" in packed
    assert "SOURCE_IDS source:official" in packed
    assert "claim:alpha" in packed


def test_confirmed_without_reason_is_unverifiable() -> None:
    mapped = map_verdicts(
        [{"claim_id": "n", "verification_class": "only_web"}],
        results_by_claim={
            "n": {
                "claim_id": "n",
                "verdict": "confirmed",
                "reason": "   ",
                "source_ids": ["src-1"],
            }
        },
        known_source_ids=["src-1"],
    )
    assert mapped[0]["verdict"] == "unverifiable"
    assert mapped[0]["reason"] == "verifier_missing_reason"


def test_sample_is_stable_prefix_by_proposition_not_one_per_claim() -> None:
    claims = [
        {
            "claim_id": f"claim:{index}",
            "text": f"Fact {index}",
            "claim_type": "material",
            "temporal_scope": None,
        }
        for index in range(6)
    ]
    sampled = sample_propositions(claims, max_claims=4)
    assert sampled["algorithm"] == SAMPLE_ALGORITHM
    assert sampled["universe_size"] == 6
    assert len(sampled["selected_claim_ids"]) == 4
    assert len(sampled["unsampled_claim_ids"]) == 2
    chunked = chunk_batches(
        sampled["selected"],
        max_claims_per_attempt=2,
        max_attempts=2,
    )
    assert len(chunked["batches"]) == 2
    assert [len(batch) for batch in chunked["batches"]] == [2, 2]
    assert chunked["over_budget"] == []


def test_survival_does_not_treat_origin_class_as_truth() -> None:
    verdicts = [
        {
            "claim_id": "a",
            "verdict": "confirmed",
            "reason": "ok",
            "verification_class": "only_web",
        },
        {
            "claim_id": "b",
            "verdict": "refuted",
            "reason": "no",
            "verification_class": "only_x",
        },
        {
            "claim_id": "c",
            "verdict": "unverifiable",
            "reason": "gap",
            "verification_class": "x_verified_web",
        },
    ]
    block = survival_block(verdicts, retained=5)
    assert block["confirmed"] == 1
    assert block["refuted"] == 1
    assert block["unverifiable"] == 1
    assert block["sampled"] == 3
    assert block["unsampled"] == 2
    assert block["retained"] == 5
    assert block["rate"] == 1 / 3
    assert block["retained_rate"] == 0.2
    assert block["coverage"] == 3 / 5
    assert block["by_verification_class"]["only_web"]["confirmed"] == 1
    assert block["by_verification_class"]["only_x"]["refuted"] == 1
    assert block["by_verification_class"]["only_x"]["rate"] == 0.0
    empty = survival_block(
        [{"claim_id": "a", "verdict": "confirmed", "verification_class": "only_web"}],
        retained=1,
    )
    assert empty["by_verification_class"]["only_x"]["rate"] == "not_measured"
    notes = verdict_notes(verdicts)
    assert notes[0].startswith("adversarial_verdict a: confirmed")
    mapped = map_verdicts(
        [{"claim_id": "z", "verification_class": "only_web"}],
        results_by_claim={},
        failed_claim_ids=["z"],
        failed_reason="verifier_tool_policy",
    )
    assert mapped[0]["verdict"] == "unverifiable"
    assert mapped[0]["reason"] == "verifier_tool_policy"
    assert mapped[0]["verification_class"] == "only_web"
    bare = map_verdicts(
        [{"claim_id": "n", "verification_class": "only_web"}],
        results_by_claim={
            "n": {
                "claim_id": "n",
                "verdict": "confirmed",
                "reason": "no packet",
                "source_ids": [],
            }
        },
    )
    assert bare[0]["verdict"] == "unverifiable"
    assert bare[0]["reason"] == "verifier_missing_evidence"
    orphan = map_verdicts(
        [{"claim_id": "n", "verification_class": "only_web"}],
        results_by_claim={
            "n": {
                "claim_id": "n",
                "verdict": "refuted",
                "reason": "unbound id",
                "source_ids": ["missing"],
            }
        },
        known_source_ids=["other"],
    )
    assert orphan[0]["verdict"] == "unverifiable"
    assert orphan[0]["reason"] == "verifier_missing_provenance"
    grounded = map_verdicts(
        [{"claim_id": "n", "verification_class": "only_web"}],
        results_by_claim={
            "n": {
                "claim_id": "n",
                "verdict": "confirmed",
                "reason": "retrieved packet",
                "source_ids": ["src-1"],
            }
        },
        known_source_ids=["src-1"],
    )
    assert grounded[0]["verdict"] == "confirmed"


def test_eval_gate_metric_keys_unchanged_and_survival_is_companion() -> None:
    assert METRIC_KEYS == (
        "contract_emitted",
        "retained_claims",
        "verified_retained_claims",
        "sources_retained",
        "unique_propositions",
    )
    assert "surviving_claims" not in METRIC_KEYS
    off = survival_from_receipt({"verification": {"mode": "off"}})
    assert off is None
    live = survival_from_receipt(
        {
            "verification": {
                "mode": "adversarial",
                "survival": {"confirmed": 2, "retained": 6, "rate": 2 / 6},
            }
        }
    )
    assert live["confirmed"] == 2
    assert live["retained"] == 6


def test_intake_defaults_and_rejects_invalid_verification() -> None:
    parsed = validate_research_request({"question": "q", "deliverable": "d"})
    assert parsed.verification is None
    assert "verification" not in parsed.to_dict()

    critic = candidate_profile(
        profile_id="fixture-114-intake-verifier",
        capability="ADVERSARIAL_CHECK",
    )
    sealed = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "verification": _adversarial_block(critic),
        }
    )
    assert sealed.verification is not None
    assert sealed.verification["mode"] == "adversarial"
    assert sealed.verification["sample"]["max_claims"] == 4
    assert sealed.to_dict()["verification"]["budget"]["max_attempts"] == 2

    off = validate_research_request(
        {"question": "q", "deliverable": "d", "verification": {"mode": "off"}}
    )
    assert off.verification == {"mode": "off"}

    with pytest.raises(IntakeError, match="unsupported fields"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "verification": {"mode": "off", "n": 1}}
        )
    with pytest.raises(IntakeError, match="must be one of"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "verification": {"mode": "debate"}}
        )
    with pytest.raises(IntakeError, match="integer >= 1"):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "verification": _adversarial_block(
                    critic, sample={"max_claims": 0}
                ),
            }
        )


def test_worker_schema_keeps_verification_results_optional() -> None:
    props = WORKER_OUTPUT_SCHEMA["properties"]
    assert "verification_results" in props
    assert "verification_results" not in WORKER_OUTPUT_SCHEMA["required"]
    item = props["verification_results"]["items"]
    assert item["properties"]["verdict"]["enum"] == [
        "confirmed",
        "refuted",
        "unverifiable",
    ]


def test_omitted_verification_runs_no_verifier_attempts(tmp_path: Path) -> None:
    result, provider, _, _ = _execute(
        tmp_path,
        run_id="run-114-off",
        payload=request(mode="AUTO"),
        script=_script_lens_then_verifiers(_six_claims_envelope()),
    )
    assert result.state == "COMPLETED"
    assert len(provider.invocations) == 1
    assert _verification_attempts(result) == []
    assert not any(
        event.get("event_type") == "verification_planned"
        for event in result.journal_events
    )
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    notes = " ".join(contract.document["synthesis"]["limitations"])
    assert "adversarial_verdict" not in notes
    _, _, receipt = _seal_controller_result(tmp_path, result)
    assert receipt["verification"]["mode"] == "off"
    assert survival_from_receipt(receipt) is None


def test_batched_wave_two_attempts_not_one_per_claim(tmp_path: Path) -> None:
    critic = candidate_profile(
        profile_id="fixture-114-verifier-batch",
        capability="ADVERSARIAL_CHECK",
    )
    result, provider, _, critic = _execute(
        tmp_path,
        run_id="run-114-batch",
        payload=request(mode="AUTO", verification=_adversarial_block(critic)),
        script=_script_lens_then_verifiers(_six_claims_envelope()),
        verifier=critic,
    )
    assert result.state == "COMPLETED"
    verifier_attempts = _verification_attempts(result)
    assert len(verifier_attempts) == 2
    assert len(provider.invocations) == 3
    verifier_objectives = [
        str(invocation.branch.get("objective") or "")
        for invocation in provider.invocations
        if str(invocation.branch.get("branch_id") or "").startswith(
            "branch:verification:"
        )
    ]
    assert verifier_objectives
    assert any("QUOTE Official fact number" in text for text in verifier_objectives)
    assert any("SOURCE_IDS " in text for text in verifier_objectives)
    block = result.verification or {}
    assert block["mode"] == "adversarial"
    assert block["sample"]["universe_size"] == 6
    assert len(block["sample"]["selected_claim_ids"]) == 4
    assert len(block["sample"]["unsampled_claim_ids"]) == 2
    assert block["attempts"]["planned"] == 2
    assert block["attempts"]["executed"] == 2
    claim_ids = {row["claim_id"] for row in result.claims}
    for row in block["verdicts"]:
        assert row["claim_id"] in claim_ids
    confirmed = {row["claim_id"] for row in block["verdicts"] if row["verdict"] == "confirmed"}
    assert len(confirmed) == 2
    assert block["survival"]["retained"] == 6
    assert block["survival"]["sampled"] == 4
    assert block["survival"]["unsampled"] == 2
    assert block["survival"]["confirmed"] == 2
    web_class = block["survival"]["by_verification_class"]["only_web"]
    assert web_class["sampled"] >= 1
    assert web_class["rate"] != "not_measured"
    sampled_ids = {row["claim_id"] for row in block["verdicts"]}
    for claim_id in block["sample"]["unsampled_claim_ids"]:
        assert claim_id not in sampled_ids
    assert all(row["verdict"] != "refuted" or row["claim_id"] in sampled_ids for row in block["verdicts"])
    for row in block["verdicts"]:
        if row["verdict"] in {"confirmed", "refuted"}:
            assert row["source_ids"]
    for row in result.claims:
        assert row.get("verification_class") in {None, "only_web", "only_x", "x_verified_web"}
    original_classes = {
        row["claim_id"]: row.get("verification_class") for row in result.claims
    }
    for verdict in block["verdicts"]:
        if verdict["verdict"] == "confirmed" and verdict["claim_id"] in original_classes:
            assert (
                original_classes[verdict["claim_id"]]
                == next(
                    item["verification_class"]
                    for item in result.claims
                    if item["claim_id"] == verdict["claim_id"]
                )
            )
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    notes = contract.document["synthesis"]["limitations"]
    assert any(item.startswith("adversarial_verdict ") for item in notes)
    synthesis_ids = {
        row["claim_id"] for row in contract.document["synthesis"]["claims"]
    }
    assert len(synthesis_ids) == 6
    _, _, receipt = _seal_controller_result(tmp_path, result)
    assert receipt["verification"]["mode"] == "adversarial"
    assert receipt["pre_verification"]["retained_claims"] == 6
    assert "verified_retained_claims" in receipt["pre_verification"]
    assert receipt["verification"]["survival"]["confirmed"] == 2
    live = survival_from_receipt(receipt)
    assert live is not None
    assert live["confirmed"] == 2
    genealogy = {row["branch_id"]: row for row in result.branch_genealogy}
    for attempt in verifier_attempts:
        assert genealogy[attempt.branch_id].get("verification_of") == result.run_id


def test_verifier_tool_policy_marks_batch_unverifiable(tmp_path: Path) -> None:
    critic = candidate_profile(
        profile_id="fixture-114-verifier-policy",
        capability="ADVERSARIAL_CHECK",
    )
    result, provider, _, critic = _execute(
        tmp_path,
        run_id="run-114-policy",
        payload=request(mode="AUTO", verification=_adversarial_block(critic)),
        script=_script_lens_then_verifiers(
            _six_claims_envelope(), fail_verifier=True
        ),
        verifier=critic,
    )
    assert result.state == "COMPLETED"
    assert _verification_attempts(result)
    assert any(
        attempt.outcome and attempt.outcome.get("code") == TOOL_POLICY_VIOLATION
        for attempt in _verification_attempts(result)
    )
    block = result.verification or {}
    assert block["verdicts"]
    assert all(row["verdict"] == "unverifiable" for row in block["verdicts"])
    assert all(row["reason"] == "verifier_tool_policy" for row in block["verdicts"])
    assert len(provider.invocations) == 1 + len(_verification_attempts(result))


def test_duplicate_verifier_profile_fails_closed(tmp_path: Path) -> None:
    lens = candidate_profile(
        profile_id="fixture-114-same",
        capability="DISCOVERY",
    )
    result, _, _, _ = _execute(
        tmp_path,
        run_id="run-114-same-profile",
        payload=request(mode="AUTO", verification=_adversarial_block(lens)),
        script=_script_lens_then_verifiers(_six_claims_envelope()),
        lens=lens,
        verifier=lens,
    )
    assert result.state == "FAILED"
    assert (result.error or {}).get("code") == "VERIFIER_PROFILE_NOT_DISTINCT"
    assert _verification_attempts(result) == []
