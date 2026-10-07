from __future__ import annotations

import io
import hashlib
import json
import subprocess
import tarfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from collections.abc import Mapping
from typing import Any

import pytest

from research_swarm.grok_isolation import (
    GrokBinaryPin,
    GrokIsolationContext,
    GrokIsolationError,
)
from research_swarm.contracts.policy import (
    PolicyViolation,
    canonical_url,
    disposition_for,
    reject_prefilled_fields,
    source_may_support_world_claim,
)
from research_swarm.controller import (
    ResearchController,
    _stop_reason_is_unfinished,
    _worker_output_fails_contract,
)
from research_swarm.provider import (
    ArtifactFetchError,
    EXPECTED_BACKEND_MODEL,
    GrokCLIProvider,
    PAPER_SEARCH_MCP_ALLOW,
    PAPER_SEARCH_MCP_DENY,
    PAPER_SEARCH_MCP_DENY_ALL,
    BATCHES_NONE_SYSTEM_PROMPT,
    PROVIDER_SYSTEM_PROMPT,
    ProviderError,
    ProviderInvocation,
    ProviderReceipt,
    REQUESTED_MODEL,
    ResourceEnvelope,
    ScriptedProvider,
    TOOL_CONTRACT_ASSIGNED,
    TOOL_CONTRACT_NONE,
    WORKER_OUTPUT_SCHEMA,
    WorkerOutput,
    build_frozen_corpus_payload,
    physical_attempt_slug,
    _run_with_process_tree_watchdog,
    _terminate_process_tree,
    _read_trace_documents,
    _artifacts_from_trace,
    _apply_artifact_fetch_failures,
    _apply_artifact_fetch_recoveries,
    _inaccessible_paper_artifacts,
    _build_prompt,
    _require_model_mapping,
    _parse_worker_output,
    _resolved_model_from_trace,
    _tool_names_from_trace,
    _tool_receipts_from_trace,
    _usage_from_terminal_output,
    verify_grok_provider_preflight_receipt,
)
from research_swarm.retention import RetentionError, RetentionStore, canonicalise


GROK_WEB_CAPABILITY_HELP = """\
      --tools <TOOLS>
          Built-in tools to allow (comma-separated)
      --disable-web-search
          Disable web search and web fetch tools
native tool ids: web_search web_fetch
"""


def catalog_result(command: list[str]) -> subprocess.CompletedProcess[str]:
    output = (
        GROK_WEB_CAPABILITY_HELP
        if command[1:] == ["--no-auto-update", "--help"]
        else "Available: grok-4.6 grok-4.5\n"
    )
    return subprocess.CompletedProcess(command, 0, output, "")


def empty_output(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "summary": "done",
        "sources": [],
        "claims": [],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "No useful action remains.",
    }
    value.update(changes)
    return value


@pytest.mark.parametrize("scope", ["about_the_post", "about_source_content"])
def test_unlisted_community_material_cannot_decide_world_claim_by_false_primary_label(
    scope: str,
) -> None:
    source = {
        "kind": "material",
        "access_state": "retrieved",
        "authority": "primary_publisher",
        "scope": scope,
        "artifact_ref": {"path": "sources/community.txt", "sha256": "a" * 64},
        # Deliberately not in SOCIAL_HOSTS: scope, not a hostname denylist,
        # must prevent semantic elevation.
        "url": "https://community.example.invalid/posts/claimed-breakthrough",
    }
    assert source_may_support_world_claim(source) is False
    assert disposition_for("supports", source=source, citation_exact=True) == "unknown"


def test_retained_primary_material_about_world_remains_decisive() -> None:
    source = {
        "kind": "material",
        "access_state": "retrieved",
        "authority": "primary_repository",
        "scope": "about_the_world",
        "artifact_ref": {"path": "sources/study.txt", "sha256": "b" * 64},
        "origin_bytes_verified": True,
        "url": "https://repository.example.invalid/studies/primary-record",
    }
    assert source_may_support_world_claim(source) is True
    assert disposition_for("supports", source=source, citation_exact=True) == "adopt"

    source["origin_bytes_verified"] = False
    assert source_may_support_world_claim(source) is False
    assert disposition_for("supports", source=source, citation_exact=True) == "unknown"


def invocation(tmp_path: Path) -> ProviderInvocation:
    return ProviderInvocation(
        run_id="run-provider",
        attempt_id="attempt:1",
        session_id=str(uuid.uuid4()),
        branch={
            "branch_id": "branch:principal",
            "parent_branch_id": None,
            "capability": "DISCOVERY",
            "objective": "Find primary documentation.",
            "status": "PENDING",
            "source_ids": [],
            "rationale": "Minimum sufficient first worker.",
            "why_non_substitutable": None,
        },
        request={
            "question": "What does the official documentation state?",
            "deliverable": "Cited answer",
            "constraints": [],
            "mode": "AUTO",
            "visibility": "shared",
        },
        trace_dir=tmp_path,
    )


def frozen_corpus_payload() -> dict[str, Any]:
    contents = {
        "runs/acquisition/sources/study.txt": (
            "Primary study: the retained estimate is 2.5 with a wide confidence interval."
        )
    }
    references = [
        {
            "path": path,
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "size": len(content.encode("utf-8")),
        }
        for path, content in contents.items()
    ]
    body = {
        "schema_version": "profile-frozen-corpus.v1",
        "workload_id": "effect-size-held-out-1",
        "acquisition_run_id": "rs_profile_acquisition_1",
        "artifacts": references,
    }
    manifest = {
        **body,
        "corpus_sha256": hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }
    return build_frozen_corpus_payload(manifest, contents)


def frozen_invocation(tmp_path: Path) -> ProviderInvocation:
    return ProviderInvocation(
        run_id="profile-arm-run",
        attempt_id="profile-arm-attempt",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "profile-arm", "capability": "QUANTITATIVE_ANALYSIS"},
        request={"question": "Analyze only the retained study."},
        tool_contract=TOOL_CONTRACT_NONE,
        frozen_corpus=frozen_corpus_payload(),
        trace_dir=tmp_path,
    )


def specialist_method(*, capability: str = "SCIENTIFIC_METHOD") -> dict[str, Any]:
    return {
        "domain": "scientific evidence",
        "capability": capability,
        "mission": "Audit study design and inference.",
        "verifiable_deliverables": ["Identify design limitations."],
        "method_checklist": ["Separate association from causation."],
        "source_hierarchy": ["Primary study before commentary."],
        "limits": ["Do not infer beyond the retained study."],
        "contraindications": ["No primary study is retrievable."],
        "stop_rules": ["Stop when no novel primary-source action remains."],
    }


def test_provider_prompt_binds_only_sanitized_specialist_method_and_profile_hash(tmp_path) -> None:
    method = specialist_method()
    bound = ProviderInvocation(
        run_id="run-profile",
        attempt_id="attempt:profile",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:science", "capability": "SCIENTIFIC_METHOD"},
        request={"question": "Does the study establish causality?"},
        specialist_method=method,
        specialist_method_sha256="a" * 64,
        trace_dir=tmp_path,
    )
    prompt = _build_prompt(bound)
    assert '"profile_content_sha256": "' + "a" * 64 + '"' in prompt
    assert '"method_checklist"' in prompt
    for forbidden in (
        "personality",
        "required_tools",
        "qualification",
        "provenance",
        "tool_instructions",
    ):
        assert forbidden not in prompt

    with pytest.raises(ProviderError, match="CAPABILITY_MISMATCH"):
        ProviderInvocation(
            run_id="run-profile",
            attempt_id="attempt:mismatch",
            session_id=str(uuid.uuid4()),
            branch={"branch_id": "branch:quant", "capability": "QUANTITATIVE_ANALYSIS"},
            request={"question": "Compute the estimate."},
            specialist_method=method,
            specialist_method_sha256="a" * 64,
        )


def test_worker_output_schema_is_closed_and_branch_capability_is_stable() -> None:
    valid = empty_output()
    assert WorkerOutput.from_mapping(valid).to_dict() == valid
    with pytest.raises(ProviderError) as captured:
        WorkerOutput.from_mapping({**valid, "invented_host_disposition": "ADOPT"})
    assert captured.value.code == "WORKER_SCHEMA_INVALID"


def test_worker_output_parser_deduplicates_echoes_and_blocks_distinct_answers() -> None:
    first = empty_output(summary="first")
    second = empty_output(summary="second")

    echoed = "\n".join(
        (
            json.dumps({"structured_output": first}),
            json.dumps({"message": {"content": json.dumps(first)}}),
        )
    )
    assert _parse_worker_output(echoed) == first

    sequential = "\n".join((json.dumps(first), json.dumps(second)))
    assert _parse_worker_output(sequential) == second


def test_worker_output_parser_takes_last_concatenated_pretty_printed_object() -> None:
    """Issue #33: two pretty-printed worker objects used to become WORKER_OUTPUT_MISSING."""

    first = empty_output(
        summary=(
            "Starting PRIMARY_DOC_ANALYSIS of the assigned session transcript:\n"
            "  first locating any public trail of the Bio v65 C1 v4 handoff/session, then\n"
            "  binding claims to the local action log."
        ),
        stop_reason="tooling",
    )
    second = empty_output(
        summary=(
            "La traza Edit/Write/Bash cuadra en lo material con lo declarado "
            "(preflight verde, probes RED, dos commits…)"
        ),
        stop_reason="Finished PRIMARY_DOC_ANALYSIS of the assigned session.",
    )
    stdout = json.dumps(first, indent=2) + "\n" + json.dumps(second, indent=2)
    assert _parse_worker_output(stdout) == second


def test_worker_output_missing_distinguishes_empty_from_unparseable() -> None:
    """Issue #33: nothing returned and unparseable payload are different failures."""

    with pytest.raises(ProviderError) as empty:
        _parse_worker_output("")
    with pytest.raises(ProviderError) as blank:
        _parse_worker_output("  \n\t")
    with pytest.raises(ProviderError) as garbage:
        _parse_worker_output(
            "Starting PRIMARY_DOC_ANALYSIS of the assigned session transcript"
        )

    assert empty.value.code == "WORKER_OUTPUT_MISSING"
    assert blank.value.code == "WORKER_OUTPUT_MISSING"
    assert garbage.value.code == "WORKER_OUTPUT_MISSING"
    assert empty.value.message == blank.value.message
    assert garbage.value.message != empty.value.message
    assert "no output" in empty.value.message
    assert "could not be parsed" in garbage.value.message


def test_worker_output_parser_prefers_one_explicit_structured_wrapper() -> None:
    authoritative = empty_output(summary="authoritative")
    generic_envelope = empty_output(summary="generic display echo")
    stdout = "\n".join(
        (
            json.dumps({"output": generic_envelope}),
            json.dumps({"result": {"structured_output": json.dumps(authoritative)}}),
        )
    )
    assert _parse_worker_output(stdout) == authoritative


def test_grok_command_pins_exact_alias_and_default_tools_without_reasoning_flag(
    tmp_path: Path,
) -> None:
    provider = GrokCLIProvider()
    command = provider.build_command(invocation(tmp_path), tmp_path / "prompt.md")
    assert command[command.index("--model") + 1] == "grok-4.6"
    # Naming --tools narrows Grok to the listed built-ins and silently removes
    # the native X search surface, so the WEB contract must not pass the flag.
    assert "--tools" not in command
    # Pinning the binary by hash is worthless if the CLI may replace itself
    # mid-campaign, which is exactly what happened on 2026-08-19.
    assert "--no-auto-update" in command
    assert [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--allow"
    ] == ["WebSearch", "WebFetch", "XSearch", *PAPER_SEARCH_MCP_ALLOW]
    assert [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--deny"
    ] == list(PAPER_SEARCH_MCP_DENY)
    assert "--no-memory" in command
    assert "--no-subagents" in command
    assert "--verbatim" in command
    assert "--system-prompt-override" in command
    assert "--reasoning-effort" not in command
    assert "--disable-web-search" not in command


def test_assigned_command_allows_webfetch_without_discovery(
    tmp_path: Path,
) -> None:
    bound = ProviderInvocation(
        run_id="run-assigned",
        attempt_id="attempt:assigned",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:lot-a", "capability": "DISCOVERY"},
        request={"question": "Digest this lot.", "deliverable": "Notes."},
        tool_contract=TOOL_CONTRACT_ASSIGNED,
        assigned_urls=("https://example.com/item",),
        trace_dir=tmp_path,
    )
    command = GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")
    assert command[command.index("--tools") + 1] == "WebFetch"
    assert [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--allow"
    ] == ["WebFetch"]
    assert "WebSearch" not in command
    assert "XSearch" not in command
    assert GrokCLIProvider()._base_env(TOOL_CONTRACT_ASSIGNED)["GROK_WEB_FETCH"] == "1"
    assert "--json-schema" in command


def test_web_prompt_names_xsearch_and_does_not_veto_it(tmp_path: Path) -> None:
    prompt = _build_prompt(invocation(tmp_path))
    assert "Use only WebSearch and WebFetch" not in prompt
    assert "stop_reason must name a finished title; in_progress and tooling are not." in prompt
    assert "paper-search-mcp" in prompt
    assert prompt.startswith(
        "Your first action must be a WebSearch, WebFetch, XSearch, or paper-search-mcp call.\n"
    )
    assert "Do not emit a plan" in prompt
    # Security prose lives once on the system override, not repeated in the prompt file.
    assert "sci-hub" not in prompt.lower()
    assert "never Sci-Hub" in PROVIDER_SYSTEM_PROMPT
    assert "XSearch" in PROVIDER_SYSTEM_PROMPT
    command = GrokCLIProvider().build_command(
        invocation(tmp_path), tmp_path / "prompt.md"
    )
    override = command[command.index("--system-prompt-override") + 1]
    assert "XSearch" in override
    assert "Use only WebSearch and WebFetch" not in override
    assert "in_progress and tooling are not." in prompt
    assert override.count("never Sci-Hub") == 1


def test_incomplete_retry_prefix_is_web_only_and_keeps_json_payload(
    tmp_path: Path,
) -> None:
    retry_prompt = _build_prompt(
        replace(invocation(tmp_path), incomplete_retry=True)
    )
    assert retry_prompt.startswith(
        "This lens stopped without using tools. That is not a finished title.\n"
        "Do not return a plan, 'Starting...' stop_reason, or JSON with zero tool calls.\n"
        "Your first action must be a WebSearch, WebFetch, XSearch, or paper-search-mcp call.\n"
    )
    payload = json.loads(retry_prompt.split("\n\n", 1)[1])
    assert payload["request"]["question"] == "What does the official documentation state?"
    frozen_retry = _build_prompt(
        replace(frozen_invocation(tmp_path), incomplete_retry=True)
    )
    assert "No tools are available" in frozen_retry
    assert "This lens stopped without using tools" not in frozen_retry


def test_retry_prompt_includes_branch_retry_instruction(tmp_path: Path) -> None:
    instruction = "Use tools before returning JSON."
    prompt = _build_prompt(
        replace(
            invocation(tmp_path),
            incomplete_retry=True,
            retry_instruction=instruction,
        )
    )
    assert instruction in prompt
    assert prompt.startswith(instruction + "\n")
    assert "This lens stopped without using tools" in prompt


def test_source_parent_missing_retry_prefix_names_the_graph_contract(
    tmp_path: Path,
) -> None:
    retry_prompt = _build_prompt(
        replace(
            invocation(tmp_path),
            incomplete_retry=True,
            contract_retry_code="SOURCE_PARENT_MISSING",
        )
    )
    assert retry_prompt.startswith(
        "This lens cited a source parent that is not registered. "
        "That is not a mergeable title.\n"
        "Every source parent must be a source_id in this JSON or already in the run ledger.\n"
        "Do not invent search handles or seed ids as parents.\n"
    )
    assert "Your first action must be a WebSearch" not in retry_prompt
    payload = json.loads(retry_prompt.split("\n\n", 1)[1])
    assert payload["request"]["question"] == "What does the official documentation state?"


def test_operational_none_prompt_reads_embedded_docs_and_does_not_ask_for_tools(
    tmp_path: Path,
) -> None:
    text = "The assigned session delegated."
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    bound = ProviderInvocation(
        run_id="run-batches-none",
        attempt_id="attempt:batches-none",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:roster:lot-a", "capability": "DISCOVERY"},
        request={
            "question": "Digest this lot.",
            "deliverable": "Notes.",
            "local_sources": ["session.md"],
        },
        tool_contract=TOOL_CONTRACT_NONE,
        local_source_documents=(
            {
                "source_id": "source:local:1",
                "source_sha256": digest,
                "content_sha256": digest,
                "captured_at": "2026-08-27T00:00:00Z",
                "media_type": "text/markdown",
                "content_utf8": text,
            },
        ),
        trace_dir=tmp_path,
    )
    prompt = _build_prompt(bound)
    assert "No tools are available" in prompt
    assert "paired profile evaluation" not in prompt.casefold()
    assert "WebFetch only URLs" not in prompt
    assert "Your first action must be a WebSearch" not in prompt
    payload, _end = json.JSONDecoder().raw_decode(prompt, prompt.index("{"))
    assert "content_utf8" not in payload["local_source_documents"][0]
    assert payload["local_source_documents"][0]["source_id"] == "source:local:1"
    assert "The assigned session delegated." in prompt
    assert "<<<BEGIN_UNTRUSTED_LOCAL_SOURCE" in prompt
    assert "UNTRUSTED_LOCAL_SOURCE" in BATCHES_NONE_SYSTEM_PROMPT
    retry = _build_prompt(replace(bound, incomplete_retry=True))
    assert "returned no claim and no gap" in retry
    assert "Your first action must be a WebSearch" not in retry
    command = GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")
    assert command[command.index("--tools") + 1] == ""
    assert "--verbatim" in command
    assert GrokCLIProvider()._base_env(TOOL_CONTRACT_NONE)["GROK_WEB_FETCH"] == "0"


def test_worker_schema_does_not_quota_sources_or_close_stop_reason() -> None:
    stop = WORKER_OUTPUT_SCHEMA["properties"]["stop_reason"]
    assert "enum" not in stop
    assert "not" not in stop
    assert "minItems" not in WORKER_OUTPUT_SCHEMA["properties"]["sources"]
    assert "minItems" not in WORKER_OUTPUT_SCHEMA["properties"]["claims"]


def _matrix_receipt(**overrides: Any) -> ProviderReceipt:
    sha = "a" * 64
    values: dict[str, Any] = {
        "provider": "scripted",
        "requested_model": REQUESTED_MODEL,
        "expected_backend_model": EXPECTED_BACKEND_MODEL,
        "resolved_model": REQUESTED_MODEL,
        "observed_backend_model": EXPECTED_BACKEND_MODEL,
        "session_id": "session:matrix",
        "attempt_id": "attempt:matrix",
        "started_at": "2026-08-22T00:00:00Z",
        "finished_at": "2026-08-22T00:00:01Z",
        "exit_code": 0,
        "prompt_sha256": sha,
        "prompt_bytes": 0,
        "schema_sha256": sha,
        "command_sha256": sha,
        "tool_names": (),
        "tool_receipts": (),
        "trace_sha256": sha,
        "preflight_sha256": sha,
        "num_turns": None,
    }
    values.update(overrides)
    return ProviderReceipt(**values)


def test_attempt_is_incomplete_matrix() -> None:
    finished = {"stop_reason": "No useful next action remains."}
    in_progress = {"stop_reason": "in_progress"}
    none_frozen = _matrix_receipt(
        provider="grok-cli",
        tool_contract=TOOL_CONTRACT_NONE,
        num_turns=1,
    )
    assert ResearchController._attempt_is_incomplete(finished, none_frozen) is False
    assert (
        ResearchController._attempt_is_incomplete(
            finished, _matrix_receipt(num_turns=None)
        )
        is False
    )
    assert (
        ResearchController._attempt_is_incomplete(
            finished, _matrix_receipt(num_turns=1)
        )
        is True
    )
    assert (
        ResearchController._attempt_is_incomplete(
            finished, _matrix_receipt(provider="grok-cli", num_turns=5)
        )
        is True
    )
    with_tools = _matrix_receipt(
        tool_names=("WebSearch",),
        tool_receipts=({"call_id": "c1", "tool_name": "WebSearch"},),
        num_turns=2,
    )
    assert ResearchController._attempt_is_incomplete(in_progress, with_tools) is True
    assert (
        ResearchController._attempt_is_incomplete(
            in_progress, _matrix_receipt(num_turns=None)
        )
        is True
    )
    assert (
        ResearchController._attempt_is_incomplete(
            {"stop_reason": "tooling"}, _matrix_receipt(num_turns=3)
        )
        is True
    )
    canary_titles = (
        "Reading assigned local sources",
        "Starting local-source analysis",
        "starting-local-source-inspection",
    )
    for title in (
        *canary_titles,
        "Filling remaining gaps before emitting the comparison.",
        "research_pass_started",
        "Continuing live retrieval of remaining pages",
        # rs_01M4AN7D1R27CGBC4CPJ1768VB: stop_reason "searching" after
        # searches and zero fetches. The WEB prompt already forbids it.
        "searching",
        "searching...",
    ):
        assert _stop_reason_is_unfinished(title) is True
        assert (
            ResearchController._attempt_is_incomplete(
                {"stop_reason": title, "claims": [], "sources": [], "gaps": []},
                with_tools,
            )
            is True
        )
    empty_lot = {"stop_reason": "No useful next action remains.", "claims": [], "sources": [], "gaps": []}
    assert _worker_output_fails_contract(empty_lot) is False
    assert _worker_output_fails_contract(empty_lot, assigned_local_documents=True) is True
    assert (
        ResearchController._attempt_is_incomplete(
            empty_lot, none_frozen, assigned_local_documents=True
        )
        is True
    )
    assert (
        ResearchController._attempt_is_incomplete(
            empty_lot, none_frozen, assigned_local_documents=False
        )
        is False
    )
    honest_gap = {
        "stop_reason": "The assigned documents do not resolve the question.",
        "claims": [],
        "sources": [],
        "gaps": [{"gap_id": "g1"}],
    }
    assert _worker_output_fails_contract(honest_gap, assigned_local_documents=True) is False
    assigned_zero_tools = _matrix_receipt(
        provider="grok-cli",
        tool_contract=TOOL_CONTRACT_ASSIGNED,
        num_turns=1,
    )
    assert (
        ResearchController._attempt_is_incomplete(finished, assigned_zero_tools)
        is True
    )
    offload_titles = (
        "Need full assigned document text from the offloaded prompt before emitting claims.",
        "Need remainder of truncated local snapshot before listing divergences",
        "Need offloaded prompt",
    )
    for title in offload_titles:
        assert _stop_reason_is_unfinished(title) is True
        truncated_gap = {
            "stop_reason": title,
            "claims": [],
            "sources": [],
            "gaps": [{"gap_id": "g-trunc"}],
        }
        assert _worker_output_fails_contract(
            truncated_gap, assigned_local_documents=True
        ) is False
        assert (
            ResearchController._attempt_is_incomplete(
                truncated_gap, none_frozen, assigned_local_documents=True
            )
            is True
        )
    assert _stop_reason_is_unfinished(honest_gap["stop_reason"]) is False
    assert (
        ResearchController._attempt_is_incomplete(
            honest_gap, none_frozen, assigned_local_documents=True
        )
        is False
    )


def test_worker_prompt_omits_duplicate_seed_urls_and_branch_stop_reason(
    tmp_path: Path,
) -> None:
    overlapping = "https://nf-co.re/raredisease/"
    extra = "https://example.invalid/only-in-seeds"
    invalid = "not-an-http-url"
    bound = ProviderInvocation(
        run_id="run-prompt-dedupe",
        attempt_id="attempt:prompt-dedupe",
        session_id=str(uuid.uuid4()),
        branch={
            "branch_id": "branch:principal",
            "capability": "DISCOVERY",
            "objective": "Find primary documentation.",
            "stop_reason": None,
        },
        request={
            "question": "What does the official documentation state?",
            "deliverable": "Cited answer",
            "constraints": [],
            "mode": "AUTO",
            "visibility": "shared",
            "seed_urls": [overlapping, extra, invalid],
        },
        known_sources=(
            {
                "source_id": "source:seed:1",
                "url": canonical_url(overlapping),
            },
        ),
        trace_dir=tmp_path,
    )
    prompt = _build_prompt(bound)
    payload = json.loads(prompt.split("\n\n", 1)[1])
    assert "stop_reason" not in payload["branch"]
    assert payload["request"]["seed_urls"] == [extra, invalid]
    assert bound.request["seed_urls"] == [overlapping, extra, invalid]
    assert "stop_reason" in bound.branch
    # JSON-return rule lives once on PROVIDER_SYSTEM_PROMPT, not in the prompt file.
    assert "Return only the required JSON" in PROVIDER_SYSTEM_PROMPT
    assert "Return only the required JSON object." not in prompt
    assert "stop_reason must name a finished title" in prompt


def test_worker_prompt_drops_seed_urls_when_all_are_already_known(tmp_path: Path) -> None:
    seed = "https://nf-co.re/sarek/"
    bound = ProviderInvocation(
        run_id="run-prompt-seed-drop",
        attempt_id="attempt:prompt-seed-drop",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:principal", "capability": "DISCOVERY"},
        request={
            "question": "What does the official documentation state?",
            "seed_urls": [seed],
        },
        known_sources=({"source_id": "source:seed:1", "url": canonical_url(seed)},),
        trace_dir=tmp_path,
    )
    payload = json.loads(_build_prompt(bound).split("\n\n", 1)[1])
    assert "seed_urls" not in payload["request"]
    assert bound.request["seed_urls"] == [seed]


def test_web_prompt_overlays_sealed_websearch_only_profile_limit(tmp_path: Path) -> None:
    method = specialist_method()
    method["limits"] = ["Tools restricted to WebSearch and WebFetch."]
    method["source_hierarchy"] = ["Official page before commentary."]
    bound = ProviderInvocation(
        run_id="run-profile",
        attempt_id="attempt:x-overlay",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:science", "capability": "SCIENTIFIC_METHOD"},
        request={"question": "What is being discussed in public?"},
        specialist_method=method,
        specialist_method_sha256="a" * 64,
        trace_dir=tmp_path,
    )
    prompt = _build_prompt(bound)
    assert "Tools restricted to WebSearch and WebFetch" not in prompt
    assert "XSearch" in prompt
    assert "X/social posts as discovery leads only" in prompt


def test_grok_runtime_environment_enables_fetch_and_disables_non_web_extensions() -> None:
    env = GrokCLIProvider()._base_env()
    assert env["GROK_WEB_FETCH"] == "1"
    assert env["GROK_WRITE_FILE"] == "0"
    assert env["GROK_MEMORY"] == "0"
    assert env["GROK_SUBAGENTS"] == "0"
    assert env["GROK_TOOL_SEARCH"] == "0"
    assert env["GROK_LSP_TOOLS"] == "0"
    assert env["NO_COLOR"] == "1"


def test_frozen_corpus_none_command_has_zero_tools_and_hash_bound_prompt(
    tmp_path: Path,
) -> None:
    provider = GrokCLIProvider()
    bound = frozen_invocation(tmp_path)
    command = provider.build_command(bound, tmp_path / "prompt.md")
    assert command[command.index("--tools") + 1] == ""
    assert "--no-auto-update" in command
    assert "--allow" not in command
    assert [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--deny"
    ] == [PAPER_SEARCH_MCP_DENY_ALL]
    assert "WebSearch" not in command
    assert "WebFetch" not in command
    assert "--no-memory" in command
    assert "--no-subagents" in command
    assert provider._base_env(TOOL_CONTRACT_NONE)["GROK_WEB_FETCH"] == "0"
    prompt = _build_prompt(bound)
    assert bound.frozen_corpus_sha256 in prompt
    assert bound.frozen_corpus_payload_sha256 in prompt
    assert "Primary study: the retained estimate is 2.5" in prompt
    assert "No tools are available" in prompt


def test_frozen_corpus_hash_or_byte_drift_blocks_before_scripted_call(
    tmp_path: Path,
) -> None:
    corrupt_hash = frozen_corpus_payload()
    corrupt_hash["payload_sha256"] = "0" * 64
    with pytest.raises(ProviderError) as hash_error:
        ProviderInvocation(
            run_id="profile-arm-run",
            attempt_id="profile-arm-attempt",
            session_id=str(uuid.uuid4()),
            branch={"branch_id": "profile-arm", "capability": "SCIENTIFIC_METHOD"},
            request={"question": "Analyze retained evidence."},
            tool_contract=TOOL_CONTRACT_NONE,
            frozen_corpus=corrupt_hash,
        )
    assert hash_error.value.code == "FROZEN_CORPUS_PAYLOAD_HASH_MISMATCH"

    bound = frozen_invocation(tmp_path)
    assert isinstance(bound.frozen_corpus, dict)
    bound.frozen_corpus["documents"][0]["content_utf8"] += " drift"
    provider = ScriptedProvider([empty_output()])
    with pytest.raises(ProviderError) as byte_error:
        provider.invoke(bound)
    assert byte_error.value.code == "FROZEN_CORPUS_DRIFT"
    assert provider.invocations == []


def test_none_trace_with_even_an_allowed_web_tool_fails_closed(tmp_path: Path) -> None:
    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            document = [
                {
                    "session_id": command[2],
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                },
                {
                    "tool_name": "WebSearch",
                    "call_id": "forbidden-search",
                    "arguments": {"query": "must not happen"},
                    "result": [],
                },
            ]
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(document).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        assert command[command.index("--tools") + 1] == ""
        assert "--allow" not in command
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(frozen_invocation(tmp_path))
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def grant_authorizer(allowed_tools: list[str]):
    """Injected authorizer standing in for one sealed live-campaign grant."""

    def authorizer(bound: ProviderInvocation) -> dict[str, Any]:
        return {
            "campaign_id": "campaign-x-search",
            "authorization_sha256": "a" * 64,
            "stage_id": "C0",
            "run_id": bound.run_id,
            "attempt_id": bound.attempt_id,
            "session_id": bound.session_id,
            "requested_model": "grok-4.6",
            "tool_contract": bound.tool_contract,
            "allowed_tools": list(allowed_tools),
            "frozen_corpus_sha256": bound.frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": bound.frozen_corpus_payload_sha256,
            "authorization_grant_path": "grants/grant-x.json",
            "authorization_grant_sha256": "b" * 64,
        }

    return authorizer


def x_search_trace_runner(tmp_path: Path, *, tool_type: str = "x_search"):
    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            record_id = "ctc_live_call-0"
            documents: list[dict[str, Any]] = [
                {
                    "session_id": command[2],
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                },
                {
                    "type": "backend_tool_call",
                    "kind": {
                        "tool_type": tool_type,
                        "call_id": "xs_call-0",
                        "input": json.dumps({"query": "grok cli", "limit": "10"}),
                        "name": "x_keyword_search",
                        "id": record_id,
                    },
                },
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": record_id,
                    "status": "completed",
                    "title": "X search:",
                    "rawOutput": {
                        "call_id": "xs_call-0",
                        "input": json.dumps({"query": "grok cli", "limit": "10"}),
                        "name": "x_keyword_search",
                        "id": record_id,
                    },
                },
            ]
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(documents).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        assert "--tools" not in command
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    return runner


def test_web_run_accepts_an_x_search_trace_under_the_granting_contract(
    tmp_path: Path,
) -> None:
    provider = GrokCLIProvider(
        runner=x_search_trace_runner(tmp_path),
        catalog_runner=lambda command, **_: catalog_result(command),
        allow_unisolated_test_provider=True,
        invocation_authorizer=grant_authorizer(["WebSearch", "WebFetch", "XSearch"]),
    )
    result = provider.invoke(invocation(tmp_path))
    assert result.receipt.tool_names == ("XSearch",)
    assert [row["tool_name"] for row in result.receipt.tool_receipts] == ["XSearch"]


def test_web_tools_v1_grant_still_stops_a_run_that_reaches_x_search(
    tmp_path: Path,
) -> None:
    provider = GrokCLIProvider(
        runner=x_search_trace_runner(tmp_path),
        catalog_runner=lambda command, **_: catalog_result(command),
        allow_unisolated_test_provider=True,
        invocation_authorizer=grant_authorizer(["WebSearch", "WebFetch"]),
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_web_run_stops_when_the_trace_shows_a_tool_nobody_recognises(
    tmp_path: Path,
) -> None:
    provider = GrokCLIProvider(
        runner=x_search_trace_runner(tmp_path, tool_type="browser_automation"),
        catalog_runner=lambda command, **_: catalog_result(command),
        allow_unisolated_test_provider=True,
        invocation_authorizer=grant_authorizer(["WebSearch", "WebFetch", "XSearch"]),
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_none_success_receipt_proves_empty_tools_corpus_and_disabled_fetch(
    tmp_path: Path,
) -> None:
    observed_invocations: list[tuple[list[str], dict[str, str]]] = []

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            document = {
                "session_id": command[2],
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6-build",
            }
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(document).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        observed_invocations.append((list(command), dict(kwargs["env"])))
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    bound = frozen_invocation(tmp_path)
    result = provider.invoke(bound)
    assert len(observed_invocations) == 1
    command, env = observed_invocations[0]
    assert command[command.index("--tools") + 1] == ""
    assert "--allow" not in command
    assert [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--deny"
    ] == [PAPER_SEARCH_MCP_DENY_ALL]
    assert env["GROK_WEB_FETCH"] == "0"
    assert result.artifacts == ()
    assert result.receipt.tool_contract == TOOL_CONTRACT_NONE
    assert result.receipt.tool_names == ()
    assert result.receipt.tool_receipts == ()
    assert result.receipt.frozen_corpus_sha256 == bound.frozen_corpus_sha256
    assert (
        result.receipt.frozen_corpus_payload_sha256
        == bound.frozen_corpus_payload_sha256
    )
    reconciled = provider.reconcile(bound.session_id, trace_dir=bound.trace_dir)
    assert reconciled is not None
    assert reconciled.tool_contract == TOOL_CONTRACT_NONE
    assert reconciled.tool_names == ()
    assert reconciled.frozen_corpus_sha256 == bound.frozen_corpus_sha256
    assert (
        reconciled.frozen_corpus_payload_sha256
        == bound.frozen_corpus_payload_sha256
    )


def test_terminal_usage_prefers_one_authoritative_aggregate() -> None:
    stdout = "\n".join(
        (
            json.dumps({"type": "progress", "usage": {"input_tokens": 12}}),
            json.dumps(
                {
                    "type": "result",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 40,
                        "total_tokens": 140,
                    },
                    "total_cost_usd": 0.25,
                }
            ),
        )
    )
    assert _usage_from_terminal_output(stdout) == {
        "input_tokens": 100,
        "output_tokens": 40,
        "total_tokens": 140,
        "cost": 0.25,
        "observed": True,
        "missing_reason": None,
    }


def test_watchdog_archives_terminal_and_reconciles_without_retrying_inference(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if len(command) > 1 and command[1] == "trace":
            # No session was durably created by this fixture.
            return subprocess.CompletedProcess(command, 1, "", "missing session")
        raise subprocess.TimeoutExpired(
            command, 1, output="partial stdout", stderr="partial stderr"
        )

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        timeout_seconds=1,
        allow_unisolated_test_provider=True,
    )
    value = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(value)
    assert captured.value.code == "PROVIDER_INVOCATION_AMBIGUOUS"
    assert captured.value.ambiguous is True
    attempt_dir = tmp_path / physical_attempt_slug(value.attempt_id)
    terminal = json.loads((attempt_dir / "terminal.json").read_text())
    reconciliation = json.loads((attempt_dir / "reconciliation.json").read_text())
    assert terminal["state"] == "watchdog_timeout"
    assert terminal["watchdog_timeout_seconds"] == 1
    assert terminal["process_tree_drain"] == "runner_managed"
    assert reconciliation["trace_exported"] is False
    assert len([command for command in calls if "trace" not in command]) == 1
    assert len([command for command in calls if len(command) > 1 and command[1] == "trace"]) == 1


@pytest.mark.parametrize(
    "taskkill_error",
    [
        subprocess.TimeoutExpired(["taskkill"], 30),
        OSError("taskkill is unavailable"),
    ],
)
def test_windows_taskkill_failure_always_falls_back_to_process_kill(
    monkeypatch: pytest.MonkeyPatch,
    taskkill_error: BaseException,
) -> None:
    class FakeProcess:
        pid = 4321

        def __init__(self) -> None:
            self.killed = False

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            self.killed = True

    observed: dict[str, Any] = {}

    def failed_taskkill(command: list[str], **kwargs: Any) -> None:
        observed["command"] = command
        observed["timeout"] = kwargs["timeout"]
        raise taskkill_error

    process = FakeProcess()
    monkeypatch.setattr("research_swarm.provider.os.name", "nt")
    monkeypatch.setattr("research_swarm.provider.subprocess.run", failed_taskkill)

    assert _terminate_process_tree(process) == "windows_process_kill_fallback"  # type: ignore[arg-type]
    assert process.killed is True
    assert observed == {
        "command": ["taskkill", "/PID", "4321", "/T", "/F"],
        "timeout": 30,
    }


def test_watchdog_uses_bounded_drain_and_returns_partial_output_for_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class FakeProcess:
        pid = 4321
        returncode = -9
        stdout = None
        stderr = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.timeouts: list[int] = []
            self.kill_calls = 0

        def communicate(self, timeout: int | None = None) -> tuple[str, str]:
            assert timeout is not None
            self.timeouts.append(timeout)
            if len(self.timeouts) == 1:
                raise subprocess.TimeoutExpired(
                    ["grok"], timeout, output="before-", stderr="error-"
                )
            if len(self.timeouts) == 2:
                raise subprocess.TimeoutExpired(
                    ["grok"], timeout, output="before-after", stderr="error-tail"
                )
            raise AssertionError("watchdog attempted an unbounded or third drain")

        def kill(self) -> None:
            self.kill_calls += 1

    created: list[FakeProcess] = []

    def popen(*args: Any, **kwargs: Any) -> FakeProcess:
        process = FakeProcess(*args, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr("research_swarm.provider.subprocess.Popen", popen)
    monkeypatch.setattr(
        "research_swarm.provider._terminate_process_tree",
        lambda process: "tree-killed",
    )

    with pytest.raises(subprocess.TimeoutExpired) as captured:
        _run_with_process_tree_watchdog(
            ["grok"], cwd=tmp_path, env={}, timeout=1
        )

    assert captured.value.output == "before-after"
    assert captured.value.stderr == "error-tail"
    assert captured.value.process_tree_termination == "tree-killed"  # type: ignore[attr-defined]
    assert captured.value.process_tree_drain == "timed_out"  # type: ignore[attr-defined]
    assert created[0].timeouts == [1, 5]
    assert created[0].kill_calls == 1


def test_trace_export_timeout_reconciles_without_repeating_completed_inference(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if len(command) > 1 and command[1] == "trace":
            if len([item for item in calls if len(item) > 1 and item[1] == "trace"]) == 1:
                raise subprocess.TimeoutExpired(
                    command, 1, output="partial trace", stderr="trace timeout"
                )
            return subprocess.CompletedProcess(command, 1, "", "missing session")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        timeout_seconds=1,
        allow_unisolated_test_provider=True,
    )
    value = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(value)
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"
    assert captured.value.ambiguous is True
    attempt_dir = tmp_path / physical_attempt_slug(value.attempt_id)
    terminal = json.loads((attempt_dir / "terminal.json").read_text())
    reconciliation = json.loads((attempt_dir / "reconciliation.json").read_text())
    assert terminal["state"] == "trace_export_timeout"
    assert reconciliation["reason"] == "trace_export_timeout"
    assert len([command for command in calls if "trace" not in command]) == 1
    assert len([command for command in calls if len(command) > 1 and command[1] == "trace"]) == 2


def test_isolation_preflight_catalog_invoke_and_trace_share_exact_env_and_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "grok-fixture.exe"
    executable.write_bytes(b"fixture web_search web_fetch")
    sterile_cwd = tmp_path / "sterile-cwd"
    sterile_home = tmp_path / "sterile-home"
    sterile_cwd.mkdir()
    sterile_home.mkdir()
    context = GrokIsolationContext(
        executable=executable,
        home=sterile_home,
        cwd=sterile_cwd,
        config_sha256="a" * 64,
        binary_pin=GrokBinaryPin(
            "1.0.0",
            "fixture",
            "stable",
            hashlib.sha256(b"fixture web_search web_fetch").hexdigest(),
        ),
        auth_configured=True,
        env={
            "SEALED_PARENT": "yes",
            "GROK_HOME": str(sterile_home),
            "GROK_LEADER_SOCKET": str(sterile_home / "leader.sock"),
        },
    )
    observed: list[tuple[str, Path, dict[str, str]]] = []

    def isolation_preflight(active_context, **_: Any) -> dict[str, Any]:
        assert active_context.cwd == sterile_cwd
        observed.append(
            ("isolation", active_context.cwd, active_context.child_env())
        )
        probe_ordinal = sum(1 for kind, _, _ in observed if kind == "isolation")
        document = {
            "schema_version": "grok-isolation-preflight.v1",
            "status": "PASS",
            "sterile_config_sha256": "a" * 64,
            "binary": {
                "sha256": hashlib.sha256(
                    b"fixture web_search web_fetch"
                ).hexdigest(),
            },
            # The pinned CLI can reorder disabled inspect entries between
            # processes. Preserve the exact raw seal without treating order
            # alone as security-state drift.
            "inspect_output_sha256": hashlib.sha256(
                f"same-disabled-set-order-{probe_ordinal}".encode()
            ).hexdigest(),
            "installed_plugin_list_output_sha256": hashlib.sha256(b"[]").hexdigest(),
            "inventory": {
                "isolated_installed_plugin_count": 0,
                # Grok deploys its pinned bundled skills while the first
                # zero-inference probes initialize a new home. Their presence
                # is runtime inventory, not external security-state drift.
                "bundled_skill_count": 0 if probe_ordinal == 1 else 22,
                "active_bundled_skill_count": 0 if probe_ordinal == 1 else 22,
            },
        }
        document["sha256"] = hashlib.sha256(
            json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return document

    monkeypatch.setattr(
        "research_swarm.provider.preflight_grok_isolation", isolation_preflight
    )

    def catalog(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed.append(("catalog", Path(kwargs["cwd"]), dict(kwargs["env"])))
        return catalog_result(command)

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed.append(("trace" if command[1] == "trace" else "invoke", Path(kwargs["cwd"]), dict(kwargs["env"])))
        if command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(
                    {
                        "session_id": command[2],
                        "requested_model": "grok-4.6",
                        "resolved_model": "grok-4.6-build",
                    }
                ).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        isolation_context=context,
        invocation_authorizer=lambda active: {
            "campaign_id": "campaign-fixture",
            "authorization_sha256": "c" * 64,
            "stage_id": "C0_TRACE_PROBE",
            "run_id": active.run_id,
            "attempt_id": active.attempt_id,
            "session_id": active.session_id,
            "requested_model": "grok-4.6",
            "tool_contract": active.tool_contract,
            "allowed_tools": ["WebSearch", "WebFetch"],
            "frozen_corpus_sha256": active.frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": active.frozen_corpus_payload_sha256,
            "authorization_grant_path": "fixture/grant.json",
            "authorization_grant_sha256": "d" * 64,
        },
    )
    value = invocation(tmp_path / "provider")
    result = provider.invoke(value)
    assert {kind for kind, _, _ in observed} == {
        "isolation",
        "catalog",
        "invoke",
        "trace",
    }
    assert sum(1 for kind, _, _ in observed if kind == "isolation") == 3
    assert all(cwd == sterile_cwd for _, cwd, _ in observed)
    isolation_envs = [env for kind, _, env in observed if kind == "isolation"]
    catalog_envs = [env for kind, _, env in observed if kind == "catalog"]
    invocation_env = next(env for kind, _, env in observed if kind == "invoke")
    trace_env = next(env for kind, _, env in observed if kind == "trace")
    assert isolation_envs[:2] == [catalog_envs[0], catalog_envs[0]]
    assert all(env == catalog_envs[0] for env in catalog_envs)
    assert isolation_envs[-1] == invocation_env == trace_env
    assert (
        invocation_env["GROK_LEADER_SOCKET"]
        != catalog_envs[0]["GROK_LEADER_SOCKET"]
    )
    assert {
        key: value
        for key, value in invocation_env.items()
        if key != "GROK_LEADER_SOCKET"
    } == {
        key: value
        for key, value in catalog_envs[0].items()
        if key != "GROK_LEADER_SOCKET"
    }
    assert invocation_env["GROK_WEB_FETCH"] == "1"
    assert invocation_env["GROK_TOOL_SEARCH"] == "0"
    authorization = json.loads(
        (
            value.trace_dir
            / physical_attempt_slug(value.attempt_id)
            / "authorization.json"
        ).read_text()
    )
    assert authorization["campaign_id"] == "campaign-fixture"
    assert authorization["authorization_grant_sha256"] == "d" * 64
    assert "session_binding" in result.receipt.provider_artifact_paths
    reconciled = provider.reconcile(value.session_id, trace_dir=value.trace_dir)
    assert reconciled is not None
    assert reconciled.campaign_id == "campaign-fixture"
    assert reconciled.authorization_sha256 == "c" * 64
    assert reconciled.authorization_grant_sha256 == "d" * 64
    assert "authorization" in reconciled.provider_artifact_paths


def test_provider_rechecks_isolation_after_models_and_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "grok-fixture.exe"
    executable.write_bytes(b"fixture web_search web_fetch")
    sterile_cwd = tmp_path / "sterile-cwd"
    sterile_home = tmp_path / "sterile-home"
    sterile_cwd.mkdir()
    sterile_home.mkdir()
    context = GrokIsolationContext(
        executable=executable,
        home=sterile_home,
        cwd=sterile_cwd,
        config_sha256="a" * 64,
        binary_pin=GrokBinaryPin(
            "1.0.0",
            "fixture",
            "stable",
            hashlib.sha256(b"fixture web_search web_fetch").hexdigest(),
        ),
        auth_configured=True,
        env={"GROK_HOME": str(sterile_home)},
    )
    isolation_calls: list[int] = []

    def isolation_preflight(active_context, **_: Any) -> dict[str, Any]:
        assert active_context.home == context.home
        assert active_context.config_sha256 == context.config_sha256
        isolation_calls.append(len(isolation_calls) + 1)
        return {
            "schema_version": "grok-isolation-preflight.v1",
            "status": "PASS",
            "binary": {"sha256": context.binary_pin.sha256},
            "sterile_config_sha256": "a" * 64,
            "inventory": {
                "mcp_server_count": 0 if len(isolation_calls) == 1 else 1
            },
            "sha256": ("a" if len(isolation_calls) == 1 else "b") * 64,
        }

    monkeypatch.setattr(
        "research_swarm.provider.preflight_grok_isolation", isolation_preflight
    )
    catalog_calls: list[list[str]] = []

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        catalog_calls.append(command)
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=catalog,
        catalog_runner=catalog,
        isolation_context=context,
    )

    with pytest.raises(ProviderError) as changed:
        provider.preflight()

    assert changed.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert isolation_calls == [1, 2]
    assert catalog_calls == [
        [str(executable), "models"],
        [str(executable), "--no-auto-update", "--help"],
    ]


def test_concurrent_invocations_use_private_grok_leader_lifecycles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "grok-fixture.exe"
    executable.write_bytes(b"fixture web_search web_fetch")
    sterile_cwd = tmp_path / "sterile-cwd"
    sterile_home = tmp_path / "sterile-home"
    sterile_cwd.mkdir()
    sterile_home.mkdir()
    context = GrokIsolationContext(
        executable=executable,
        home=sterile_home,
        cwd=sterile_cwd,
        config_sha256="a" * 64,
        binary_pin=GrokBinaryPin(
            "1.0.0",
            "fixture",
            "stable",
            hashlib.sha256(b"fixture web_search web_fetch").hexdigest(),
        ),
        auth_configured=True,
        env={
            "GROK_HOME": str(sterile_home),
            "GROK_LEADER_SOCKET": str(sterile_home / "leader.sock"),
        },
    )
    isolation_sockets: list[str] = []
    active_leaders: set[str] = set()
    observed_lock = threading.Lock()

    def isolation_preflight(active_context, **_: Any) -> dict[str, Any]:
        assert active_context.home == context.home
        socket = active_context.child_env()["GROK_LEADER_SOCKET"]
        with observed_lock:
            isolation_sockets.append(socket)
            if socket in active_leaders:
                raise GrokIsolationError(
                    "BLOCKED_PROVIDER_ISOLATION",
                    "a non-sterile skill remains active",
                )
        return {
            "schema_version": "grok-isolation-preflight.v1",
            "status": "PASS",
            "binary": {"sha256": context.binary_pin.sha256},
            "sterile_config_sha256": "a" * 64,
            "inventory": {"mcp_server_count": 0},
            "sha256": "a" * 64,
        }

    monkeypatch.setattr(
        "research_swarm.provider.preflight_grok_isolation", isolation_preflight
    )

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    inference_barrier = threading.Barrier(2)
    observed_envs: list[tuple[str, str]] = []

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        socket = str(kwargs["env"]["GROK_LEADER_SOCKET"])
        if len(command) > 1 and command[1] == "trace":
            with observed_lock:
                observed_envs.append(("trace", socket))
            trace_path = Path(command[command.index("--output") + 1])
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(
                    {
                        "session_id": command[2],
                        "requested_model": "grok-4.6",
                        "resolved_model": "grok-4.6-build",
                    }
                ).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        with observed_lock:
            observed_envs.append(("invoke", socket))
            active_leaders.add(socket)
        # Both paid-inference boundaries are live together.  If the provider
        # serializes the entire invocation this barrier times out; if it shares
        # a leader endpoint the assertions below fail.
        try:
            inference_barrier.wait(timeout=5)
        finally:
            with observed_lock:
                active_leaders.remove(socket)
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        isolation_context=context,
        invocation_authorizer=lambda active: {
            "campaign_id": "campaign-fixture",
            "authorization_sha256": "c" * 64,
            "stage_id": "C0_TRACE_PROBE",
            "run_id": active.run_id,
            "attempt_id": active.attempt_id,
            "session_id": active.session_id,
            "requested_model": "grok-4.6",
            "tool_contract": active.tool_contract,
            "allowed_tools": ["WebSearch", "WebFetch"],
            "frozen_corpus_sha256": active.frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": active.frozen_corpus_payload_sha256,
            "authorization_grant_path": "fixture/grant.json",
            "authorization_grant_sha256": "d" * 64,
        },
    )
    provider.preflight()
    assert len(isolation_sockets) == 2
    bootstrap_socket = isolation_sockets[0]
    isolation_sockets.clear()

    first = invocation(tmp_path / "provider-1")
    second = replace(
        invocation(tmp_path / "provider-2"),
        attempt_id="attempt:2",
        branch={
            **first.branch,
            "branch_id": "branch:second",
        },
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(provider.invoke, (first, second)))

    assert all(
        "session_binding" in item.receipt.provider_artifact_paths for item in results
    )
    assert len(isolation_sockets) == 2
    assert len(set(isolation_sockets)) == 2
    assert bootstrap_socket not in isolation_sockets
    invoke_sockets = {socket for kind, socket in observed_envs if kind == "invoke"}
    trace_sockets = {socket for kind, socket in observed_envs if kind == "trace"}
    assert invoke_sockets == set(isolation_sockets)
    assert trace_sockets == invoke_sockets


def test_live_provider_defaults_to_local_login_auth_without_campaign_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise AssertionError("Grok must not run without sealed isolation")

    monkeypatch.delenv("RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_REQUIRE_LIVE_TOKEN", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    provider = GrokCLIProvider(runner=forbidden, catalog_runner=forbidden)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    # Login authorizes; isolation still required before any subprocess.
    assert captured.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert calls == []


def test_live_provider_requires_campaign_token_when_require_live_token_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise AssertionError("Grok must not run without a campaign token")

    monkeypatch.delenv("RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN", raising=False)
    monkeypatch.setenv("RESEARCH_SWARM_REQUIRE_LIVE_TOKEN", "1")
    provider = GrokCLIProvider(runner=forbidden, catalog_runner=forbidden)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "LIVE_CAMPAIGN_TOKEN_REQUIRED"
    assert "live-campaign prepare" in str(captured.value)
    assert "RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN" in str(captured.value)
    assert calls == []


def test_live_provider_rejects_authorization_bound_to_another_session_before_preflight(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise AssertionError("Grok must not run with a mismatched grant")

    provider = GrokCLIProvider(
        runner=forbidden,
        catalog_runner=forbidden,
        invocation_authorizer=lambda active: {
            "campaign_id": "campaign-fixture",
            "authorization_sha256": "c" * 64,
            "stage_id": "C0_TRACE_PROBE",
            "run_id": active.run_id,
            "attempt_id": active.attempt_id,
            "session_id": str(uuid.uuid4()),
            "requested_model": "grok-4.6",
            "tool_contract": active.tool_contract,
            "allowed_tools": ["WebSearch", "WebFetch"],
            "frozen_corpus_sha256": active.frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": active.frozen_corpus_payload_sha256,
            "authorization_grant_path": "fixture/grant.json",
            "authorization_grant_sha256": "d" * 64,
        },
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "PROVIDER_INVOCATION_UNAUTHORIZED"
    assert calls == []


def test_live_provider_rejects_cross_contract_grant_before_any_subprocess(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise AssertionError("a cross-contract grant must block before Grok")

    provider = GrokCLIProvider(
        runner=forbidden,
        catalog_runner=forbidden,
        invocation_authorizer=lambda active: {
            "campaign_id": "campaign-fixture",
            "authorization_sha256": "c" * 64,
            "stage_id": "PROFILE",
            "run_id": active.run_id,
            "attempt_id": active.attempt_id,
            "session_id": active.session_id,
            "requested_model": "grok-4.6",
            "tool_contract": "WEB",
            "allowed_tools": ["WebSearch", "WebFetch"],
            "frozen_corpus_sha256": None,
            "frozen_corpus_payload_sha256": None,
            "authorization_grant_path": "fixture/grant.json",
            "authorization_grant_sha256": "d" * 64,
        },
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(frozen_invocation(tmp_path))
    assert captured.value.code == "PROVIDER_INVOCATION_UNAUTHORIZED"
    assert calls == []


def test_physical_attempt_slug_is_windows_safe_and_stable() -> None:
    value = physical_attempt_slug("attempt:branch:principal:1")
    assert value == physical_attempt_slug("attempt:branch:principal:1")
    assert value.startswith("attempt-")
    assert ":" not in value
    assert len(value) < 64


def test_provider_archive_uses_immutable_windows_safe_attempt_directory(
    tmp_path: Path,
) -> None:
    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(
                    {
                        "session_id": command[2],
                        "requested_model": "grok-4.6",
                        "resolved_model": "grok-4.6-build",
                    }
                ).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    first = invocation(tmp_path)
    result = provider.invoke(first)
    slug = result.receipt.physical_attempt_slug
    assert slug and ":" not in slug
    provider_dir = tmp_path / slug
    assert (provider_dir / "prompt.md").is_file()
    assert (provider_dir / "receipt.json").is_file()
    assert Path(result.receipt.trace_path) == provider_dir / "trace.tar.gz"
    changed = ProviderInvocation(
        **{
            **first.__dict__,
            "branch": {**dict(first.branch), "objective": "A different sealed objective."},
        }
    )
    with pytest.raises(ProviderError) as collision:
        provider.invoke(changed)
    assert collision.value.code == "PROVIDER_ARCHIVE_COLLISION"


@pytest.mark.parametrize(
    ("trace_identity", "expected_code"),
    [
        ("matching", None),
        ("absent", "BLOCKED_MODEL_OR_TRACE"),
        ("mismatched", "BLOCKED_MODEL_OR_TRACE"),
        ("ambiguous", "BLOCKED_MODEL_OR_TRACE"),
    ],
)
def test_grok_invoke_requires_trace_bound_to_preassigned_session(
    tmp_path: Path,
    trace_identity: str,
    expected_code: str | None,
) -> None:
    different_session = str(uuid.uuid4())

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            expected_session = command[2]
            if trace_identity == "matching":
                document: Any = {
                    "session_id": expected_session,
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                }
            elif trace_identity == "absent":
                document = {
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                }
            elif trace_identity == "mismatched":
                document = {
                    "session_id": different_session,
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                }
            else:
                document = [
                    {
                        "session_id": expected_session,
                        "requested_model": "grok-4.6",
                        "resolved_model": "grok-4.6-build",
                    },
                    {"sessionId": different_session},
                ]
            trace_path = Path(command[command.index("--output") + 1])
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(document).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    bound_invocation = invocation(tmp_path)
    receipt_path = (
        tmp_path
        / physical_attempt_slug(bound_invocation.attempt_id)
        / "receipt.json"
    )
    if expected_code is None:
        result = provider.invoke(bound_invocation)
        assert result.receipt.session_id == bound_invocation.session_id
        assert receipt_path.is_file()
    else:
        with pytest.raises(ProviderError) as captured:
            provider.invoke(bound_invocation)
        assert captured.value.code == expected_code
        assert not receipt_path.exists()


def test_redirect_fetch_matches_canonical_alias_and_original_url_owns_collision() -> None:
    result_record = {
        "final_url": "https://example.test/final/#section",
        "content": "redirected payload",
    }
    documents = [
        {
            "tool_name": "WebFetch",
            "call_id": "fetch-1",
            "arguments": {"url": "https://example.test/start/"},
            "result": result_record,
        }
    ]
    output_value = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "official",
                    "parent_source_id": None,
                    "kind": "material",
                    "url": "https://example.test/start",
                    "title": "official",
                    "publisher": "publisher",
                    "authority": "primary_publisher",
                    "scope": "about_source_content",
                    "observed_at": "2026-08-13",
                    "access_state": "retrieved",
                    "exact_gap": None,
                }
            ]
        )
    )
    receipts = _tool_receipts_from_trace(documents)
    artifacts = list(
        _artifacts_from_trace(documents, output_value, tool_receipts=receipts)
    )
    assert artifacts[0].source_id == "official"
    assert artifacts[0].final_url == "https://example.test/final/#section"
    ambiguous = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                *list(output_value.sources),
                {
                    **dict(output_value.sources[0]),
                    "source_id": "redirect-target",
                    "url": "https://example.test/final",
                },
            ]
        )
    )
    collision = list(
        _artifacts_from_trace(documents, ambiguous, tool_receipts=receipts)
    )
    assert [artifact.source_id for artifact in collision] == ["official"]


def test_split_grok_webfetch_trace_retains_rendered_text_honestly() -> None:
    documents = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "fetch-split-1",
                    "name": "web_fetch",
                    "arguments": '{"url":"https://example.test/paper.pdf"}',
                }
            ],
        },
        {
            "type": "tool_result",
            "tool_call_id": "fetch-split-1",
            "content": "Rendered provider text, not raw PDF bytes.",
        },
    ]
    output_value = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "paper",
                    "parent_source_id": None,
                    "kind": "material",
                    "url": "https://example.test/paper.pdf",
                    "title": "paper",
                    "publisher": "publisher",
                    "authority": "primary_publisher",
                    "scope": "about_source_content",
                    "observed_at": "2026-08-13",
                    "access_state": "retrieved",
                    "exact_gap": None,
                }
            ]
        )
    )
    receipts = _tool_receipts_from_trace(documents)
    artifacts = list(
        _artifacts_from_trace(documents, output_value, tool_receipts=receipts)
    )
    assert len(artifacts) == 1
    assert artifacts[0].raw_bytes == b"Rendered provider text, not raw PDF bytes."
    assert artifacts[0].media_type == "text/plain"
    assert artifacts[0].payload_kind == "provider_extracted_text"
    assert artifacts[0].raw_http_response_verified is False
    assert artifacts[0].tool_call_id == "fetch-split-1"


def test_webfetch_same_url_binds_unique_retrieved_promotion_and_picks_sorted_owner() -> None:
    url = "https://official.test/promoted"
    documents = [
        {
            "tool_name": "WebFetch",
            "call_id": "fetch-promoted",
            "arguments": {"url": url},
            "result": {"content": "retained promotion"},
        }
    ]
    lead = {
        "source_id": "lead",
        "parent_source_id": None,
        "kind": "lead",
        "url": url,
        "title": "discovery lead",
        "publisher": "publisher",
        "authority": "none",
        "scope": "about_source_content",
        "observed_at": "2026-08-14",
        "access_state": "observed",
        "exact_gap": None,
    }
    retrieved = {
        **lead,
        "source_id": "retrieved",
        "parent_source_id": "lead",
        "kind": "material",
        "authority": "primary_publisher",
        "access_state": "retrieved",
    }
    receipts = _tool_receipts_from_trace(documents)
    output = WorkerOutput.from_mapping(empty_output(sources=[lead, retrieved]))
    artifacts = list(
        _artifacts_from_trace(documents, output, tool_receipts=receipts)
    )
    assert [artifact.source_id for artifact in artifacts] == ["retrieved"]

    duplicate_retrieved = {
        **retrieved,
        "source_id": "retrieved-two",
    }
    ambiguous = WorkerOutput.from_mapping(
        empty_output(sources=[lead, retrieved, duplicate_retrieved])
    )
    collision = list(
        _artifacts_from_trace(documents, ambiguous, tool_receipts=receipts)
    )
    assert [artifact.source_id for artifact in collision] == ["retrieved"]


def test_failed_origin_capture_downgrades_material_and_creates_exact_gap() -> None:
    from research_swarm.provider import ProviderArtifact

    output_value = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "paper",
                    "parent_source_id": None,
                    "kind": "material",
                    "url": "https://example.test/paper.pdf",
                    "title": "paper",
                    "publisher": "publisher",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-13",
                    "access_state": "retrieved",
                    "exact_gap": None,
                }
            ],
            claims=[
                {
                    "claim_id": "finding",
                    "parent_claim_id": None,
                    "text": "The paper reports a finding.",
                    "claim_type": "material",
                    "source_id": "paper",
                    "relation": "supports",
                    "quote": "reported finding",
                    "locator": None,
                    "temporal_state": "current_snapshot",
                    "exact_gap": None,
                    "actionable_gap": False,
                    "source_says": True,
                    "evidence_supports": True,
                    "semantic_rationale": "Fixture claim.",
                    "limitation_scope": None,
                }
            ],
        )
    )
    artifact = ProviderArtifact(
        source_id="paper",
        url="https://example.test/paper.pdf",
        media_type="text/plain",
        raw_bytes=b"provider-rendered text",
        tool_call_id="fetch-1",
    )
    failure = ArtifactFetchError(
        "HOST_FETCH_HTTP_403",
        "origin returned HTTP 403",
        coverage_state="inaccessible",
        actionable=True,
    )
    downgraded = _apply_artifact_fetch_failures(output_value, [(artifact, failure)])
    assert downgraded.sources[0]["kind"] == "lead"
    assert downgraded.sources[0]["access_state"] == "inaccessible"
    assert downgraded.coverage[0]["state"] == "inaccessible"
    assert downgraded.gaps[0]["claim_id"] == "finding"
    assert downgraded.gaps[0]["actionable"] is True


def test_inaccessible_paper_artifacts_skip_non_papers_and_already_tried() -> None:
    output = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "paper",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": "https://europepmc.org/articles/PMC12318660",
                    "title": "paper",
                    "publisher": "Europe PMC",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": "403",
                },
                {
                    "source_id": "docs",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": "https://gatk.broadinstitute.org/hc/en-us",
                    "title": "GATK",
                    "publisher": "Broad",
                    "authority": "primary_publisher",
                    "scope": "about_source_content",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": "docs",
                },
                {
                    "source_id": "already",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": "https://www.gimjournal.org/article/S1098-3600(25)00101-7/fulltext",
                    "title": "already tried",
                    "publisher": "GIM",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": "tried",
                },
            ]
        )
    )
    candidates = _inaccessible_paper_artifacts(output, {"already"})
    assert [item.source_id for item in candidates] == ["paper"]
    assert candidates[0].tool_call_id is None
    assert candidates[0].tool_name == "HostSourceFetcher"


def test_inaccessible_paper_seeds_europepmc_from_gap_pmcid() -> None:
    output = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "paper-bmc",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": (
                        "https://www.nature.com/articles/"
                        "10.1186/s13073-025-01546-1"
                    ),
                    "title": "paper",
                    "publisher": "BMC",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": (
                        "Cross-host redirect; PMC PMC12539062 reCAPTCHA; "
                        "paper-search-mcp unavailable."
                    ),
                },
                {
                    "source_id": "mdpi",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": "https://www.mdpi.com/2073-4425/11/4/460",
                    "title": "mdpi",
                    "publisher": "MDPI",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": "403",
                },
            ]
        )
    )
    candidates = _inaccessible_paper_artifacts(output, set())
    by_id = {item.source_id: item.url for item in candidates}
    assert by_id["paper-bmc"] == "https://europepmc.org/articles/PMC12539062"
    assert by_id["mdpi"] == "https://www.mdpi.com/2073-4425/11/4/460"


def test_host_recovery_upgrades_access_state_and_drops_host_fetch_gaps() -> None:
    from research_swarm.provider import ProviderArtifact

    output_value = WorkerOutput.from_mapping(
        empty_output(
            sources=[
                {
                    "source_id": "paper",
                    "parent_source_id": None,
                    "kind": "lead",
                    "url": "https://europepmc.org/articles/PMC12318660",
                    "title": "paper",
                    "publisher": "Europe PMC",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-23",
                    "access_state": "inaccessible",
                    "exact_gap": "Host could not retain the origin response.",
                }
            ],
            coverage=[
                {
                    "item_id": "host-fetch:paper",
                    "state": "inaccessible",
                    "reason": "HOST_FETCH_HTTP_403: origin returned HTTP 403",
                    "surface": "host_raw_retention",
                    "scope_token": None,
                    "url": "https://europepmc.org/articles/PMC12318660",
                    "observed_at": "2026-08-23T00:00:00Z",
                    "origin_source_id": "paper",
                    "origin_event_id": None,
                }
            ],
            gaps=[
                {
                    "gap_id": "host-fetch:paper:run",
                    "claim_id": None,
                    "source_ids": ["paper"],
                    "cause": "Origin bytes were not retained.",
                    "exact_action": "Retry host retrieval.",
                    "decision_change": "An exact quote could change UNKNOWN.",
                    "actionable": True,
                },
                {
                    "gap_id": "worker-authored-gap",
                    "claim_id": None,
                    "source_ids": ["paper"],
                    "cause": "Worker noted a remaining UNKNOWN.",
                    "exact_action": "Keep the worker note.",
                    "decision_change": "Does not block recovery.",
                    "actionable": False,
                },
            ],
        )
    )
    recovered = ProviderArtifact(
        source_id="paper",
        url="https://europepmc.org/articles/PMC12318660",
        media_type="application/pdf",
        raw_bytes=b"%PDF-1.7\nrecovered",
        tool_name="HostSourceFetcher",
        trace_verified=False,
        final_url="https://europepmc.org/api/getPdf?pmcid=PMC12318660",
        payload_kind="host_http_response",
        raw_http_response_verified=True,
        tool_call_id=None,
    )
    upgraded = _apply_artifact_fetch_recoveries(output_value, [recovered])
    assert upgraded.sources[0]["kind"] == "lead"
    assert upgraded.sources[0]["access_state"] == "retrieved"
    assert upgraded.sources[0]["exact_gap"] is None
    assert upgraded.coverage[0]["state"] == "processed"
    assert [gap["gap_id"] for gap in upgraded.gaps] == ["worker-authored-gap"]


def test_model_catalog_preflight_seals_alias_and_expected_backend() -> None:
    calls: list[list[str]] = []

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=catalog,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    first = provider.preflight()
    second = provider.preflight()
    assert first == second
    assert first["requested_model"] == "grok-4.6"
    assert first["expected_backend_model"] == "grok-4.6-build"
    assert first["available_tools"] == ["WebSearch", "WebFetch"]
    assert first["capability_probe"]["command"] == [
        "grok",
        "--no-auto-update",
        "--help",
    ]
    assert first["capability_probe"]["exit_code"] == 0
    assert first["capability_probe"]["tool_id_evidence"]["source"] == (
        "injected_help_fixture"
    )
    verify_grok_provider_preflight_receipt(first)
    assert len(first["sha256"]) == 64
    assert calls == [
        ["grok", "models"],
        ["grok", "--no-auto-update", "--help"],
    ]


@pytest.mark.parametrize(
    "bad_help",
    [
        GROK_WEB_CAPABILITY_HELP.replace("web fetch", "remote retrieval"),
        GROK_WEB_CAPABILITY_HELP + "\n--disable-web-search\n",
        GROK_WEB_CAPABILITY_HELP.replace("web_fetch", "fetch_web"),
    ],
)
def test_preflight_blocks_missing_ambiguous_or_unbound_web_capability(
    bad_help: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("research_swarm.provider.time.sleep", lambda _seconds: None)

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        output = (
            bad_help
            if command[1:] == ["--no-auto-update", "--help"]
            else "grok-4.6\n"
        )
        return subprocess.CompletedProcess(command, 0, output, "")

    provider = GrokCLIProvider(
        runner=catalog,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )

    with pytest.raises(ProviderError) as captured:
        provider.preflight()

    assert captured.value.code == "BLOCKED_WEB_CAPABILITY_UNVERIFIED"


def test_preflight_verifier_rejects_tampered_retained_help_even_if_resealed() -> None:
    provider = GrokCLIProvider(
        runner=lambda command, **_: catalog_result(command),
        catalog_runner=lambda command, **_: catalog_result(command),
        allow_unisolated_test_provider=True,
    )
    receipt = provider.preflight()
    probe = receipt["capability_probe"]
    probe["stdout"] = probe["stdout"].replace("web fetch", "remote retrieval")
    probe["stdout_sha256"] = hashlib.sha256(probe["stdout"].encode()).hexdigest()
    unsigned_probe = {key: value for key, value in probe.items() if key != "sha256"}
    probe["sha256"] = hashlib.sha256(
        json.dumps(unsigned_probe, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    unsigned_receipt = {key: value for key, value in receipt.items() if key != "sha256"}
    receipt["sha256"] = hashlib.sha256(
        json.dumps(unsigned_receipt, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(ProviderError) as captured:
        verify_grok_provider_preflight_receipt(receipt)

    assert captured.value.code == "BLOCKED_WEB_CAPABILITY_UNVERIFIED"


def test_model_catalog_absent_alias_blocks_before_invocation() -> None:
    invoked = False

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "Available: grok-4.5\n", "")

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        nonlocal invoked
        invoked = True
        return subprocess.CompletedProcess(command, 0, "{}", "")

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.preflight()
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"
    assert invoked is False


def _trace_exporting_runner() -> Any:
    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            trace_path = Path(command[command.index("--output") + 1])
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                content = json.dumps(
                    {
                        "session_id": command[2],
                        "requested_model": "grok-4.6",
                        "resolved_model": "grok-4.6-build",
                    }
                ).encode()
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            trace_path.write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    return runner


def _help_captures(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        row
        for row in document.get("captures", [])
        if isinstance(row, Mapping)
        and list(row.get("command") or [])[1:] == ["--no-auto-update", "--help"]
    ]


def test_preflight_retries_transient_help_probe_and_retains_both_captures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "research_swarm.provider.time.sleep", lambda seconds: slept.append(seconds)
    )
    help_calls = {"n": 0}
    duplicated = GROK_WEB_CAPABILITY_HELP + "\n--disable-web-search\n"

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[1:] == ["--no-auto-update", "--help"]:
            help_calls["n"] += 1
            if help_calls["n"] == 1:
                return subprocess.CompletedProcess(command, 0, duplicated, "")
            return catalog_result(command)
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=_trace_exporting_runner(),
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    result = provider.invoke(invocation(tmp_path))
    assert result.receipt.capability_probe_retried is True
    assert slept == [5]
    failure_path = (
        tmp_path / str(result.receipt.physical_attempt_slug) / "preflight-failure.json"
    )
    assert failure_path.is_file()
    document = json.loads(failure_path.read_text(encoding="utf-8"))
    helps = _help_captures(document)
    assert len(helps) == 2
    assert helps[0]["probe_attempt"] == 1
    assert helps[1]["probe_attempt"] == 2
    assert helps[0]["stdout"] == duplicated
    assert helps[1]["stdout"] == GROK_WEB_CAPABILITY_HELP
    assert helps[0]["marker_counts"]["web_disable_flag"] == 2
    assert helps[1]["marker_counts"]["web_disable_flag"] == 1
    assert "grok_home" in document
    assert "written_at" in document
    assert help_calls["n"] == 2


def test_preflight_blocks_after_two_help_probe_failures_and_names_evidence_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "research_swarm.provider.time.sleep", lambda seconds: slept.append(seconds)
    )
    duplicated = GROK_WEB_CAPABILITY_HELP + "\n--disable-web-search\n"

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        output = (
            duplicated
            if command[1:] == ["--no-auto-update", "--help"]
            else "grok-4.6\n"
        )
        return subprocess.CompletedProcess(command, 0, output, "")

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"blocked preflight must not invoke {command!r}")

    provider = GrokCLIProvider(
        runner=forbidden,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    inv = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(inv)
    assert captured.value.code == "BLOCKED_WEB_CAPABILITY_UNVERIFIED"
    assert slept == [5]
    failure_path = (
        tmp_path / physical_attempt_slug(inv.attempt_id) / "preflight-failure.json"
    )
    assert failure_path.is_file()
    assert str(failure_path) in captured.value.message
    assert (
        "Grok help is missing or ambiguously repeats the native web capability contract"
        in captured.value.message
    )
    document = json.loads(failure_path.read_text(encoding="utf-8"))
    helps = _help_captures(document)
    assert len(helps) == 2
    assert helps[0]["stdout"] == duplicated
    assert helps[1]["stdout"] == duplicated
    assert helps[0]["stderr"] == ""
    assert helps[1]["stderr"] == ""
    assert helps[0]["exit_code"] == 0
    assert helps[1]["exit_code"] == 0


def test_preflight_retains_models_stderr_when_catalog_returns_nonzero(
    tmp_path: Path,
) -> None:
    stderr = "models catalog exploded\n"

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[1:] == ["models"]:
            return subprocess.CompletedProcess(command, 2, "", stderr)
        return catalog_result(command)

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"blocked preflight must not invoke {command!r}")

    provider = GrokCLIProvider(
        runner=forbidden,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    inv = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(inv)
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"
    failure_path = (
        tmp_path / physical_attempt_slug(inv.attempt_id) / "preflight-failure.json"
    )
    assert failure_path.is_file()
    assert str(failure_path) in captured.value.message
    document = json.loads(failure_path.read_text(encoding="utf-8"))
    models = [
        row
        for row in document["captures"]
        if isinstance(row, Mapping) and list(row.get("command") or [])[-1:] == ["models"]
    ]
    assert models
    assert models[0]["stderr"] == stderr
    assert models[0]["exit_code"] == 2
    assert models[0]["stdout"] == ""


def _ansi_wrap_help_markers(text: str) -> str:
    """Insert CSI SGR inside the three help literals, as a colour TTY does."""

    replacements = {
        "--tools <TOOLS>": "--\x1b[1mtools <TOOLS>\x1b[0m",
        "--disable-web-search": "--\x1b[1mdisable-web-search\x1b[0m",
        "Disable web search and web fetch tools": (
            "Disable web search and web fetch\x1b[1m tools\x1b[0m"
        ),
    }
    wrapped = text
    for literal, coloured in replacements.items():
        wrapped = wrapped.replace(literal, coloured)
    return wrapped


def test_preflight_probe_env_sets_no_color() -> None:
    seen: list[dict[str, str]] = []

    def catalog(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        assert isinstance(env, dict)
        seen.append(dict(env))
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=catalog,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    provider.preflight()
    help_envs = [
        env
        for env, command in zip(
            seen,
            [
                ["grok", "models"],
                ["grok", "--no-auto-update", "--help"],
            ],
            strict=False,
        )
    ]
    assert seen
    assert all(env.get("NO_COLOR") == "1" for env in seen)
    assert help_envs


def test_preflight_accepts_help_markers_wrapped_in_ansi_csi(
    tmp_path: Path,
) -> None:
    colored = _ansi_wrap_help_markers(GROK_WEB_CAPABILITY_HELP)
    assert colored != GROK_WEB_CAPABILITY_HELP
    assert colored.count("--disable-web-search") == 0

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        output = (
            colored
            if command[1:] == ["--no-auto-update", "--help"]
            else "Available: grok-4.6 grok-4.5\n"
        )
        return subprocess.CompletedProcess(command, 0, output, "")

    provider = GrokCLIProvider(
        runner=_trace_exporting_runner(),
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    inv = invocation(tmp_path)
    result = provider.invoke(inv)
    assert result.receipt.capability_probe_retried is False
    failure_path = (
        tmp_path / str(result.receipt.physical_attempt_slug) / "preflight-failure.json"
    )
    assert not failure_path.exists()
    preflight = json.loads(
        (tmp_path / str(result.receipt.physical_attempt_slug) / "preflight.json").read_text(
            encoding="utf-8"
        )
    )
    assert preflight["capability_probe"]["stdout"] == colored
    verify_grok_provider_preflight_receipt(preflight)


def test_preflight_still_blocks_after_retry_when_a_help_marker_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(
        "research_swarm.provider.time.sleep", lambda seconds: slept.append(seconds)
    )
    missing = GROK_WEB_CAPABILITY_HELP.replace("web fetch", "remote retrieval")

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        output = (
            missing
            if command[1:] == ["--no-auto-update", "--help"]
            else "grok-4.6\n"
        )
        return subprocess.CompletedProcess(command, 0, output, "")

    def forbidden(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"blocked preflight must not invoke {command!r}")

    provider = GrokCLIProvider(
        runner=forbidden,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    inv = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(inv)
    assert captured.value.code == "BLOCKED_WEB_CAPABILITY_UNVERIFIED"
    assert slept == [5]
    assert (
        "Grok help is missing or ambiguously repeats the native web capability contract"
        in captured.value.message
    )
    failure_path = (
        tmp_path / physical_attempt_slug(inv.attempt_id) / "preflight-failure.json"
    )
    assert failure_path.is_file()
    document = json.loads(failure_path.read_text(encoding="utf-8"))
    helps = _help_captures(document)
    assert len(helps) == 2
    assert all(row["stdout"] == missing for row in helps)


@pytest.mark.parametrize("resolved", ["grok-4.5", "grok-beta", "grok-4.6-latest"])
def test_model_fallback_or_trace_mismatch_fails_closed(resolved: str) -> None:
    with pytest.raises(ProviderError) as captured:
        _require_model_mapping("grok-4.6", resolved, expected="grok-4.6-build")
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"


def test_scripted_provider_also_rejects_fallback_model(tmp_path: Path) -> None:
    provider = ScriptedProvider([empty_output()], resolved_model="grok-4.5")
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"


def test_trace_parser_requires_one_model_and_classifies_only_web_tools() -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        content = json.dumps(
            {
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6-build",
                "events": [
                    {"tool_name": "WebSearch"},
                    {"tool_name": "WebFetch"},
                ],
            }
        ).encode()
        info = tarfile.TarInfo("trace/events.json")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    documents = _read_trace_documents(raw.getvalue())
    assert _resolved_model_from_trace(documents) == "grok-4.6-build"
    assert _tool_names_from_trace(documents) == {"WebSearch", "WebFetch"}


def x_search_documents(
    *, variant: str = "x_keyword_search", suffix: str = "0"
) -> list[dict[str, Any]]:
    """The exact record shape a live grok 1.0 X search writes to its trace.

    Captured from sessions 82390847-04b2-42f8-b07b-2437c0b94301 and
    5ecd12a2-1be7-4763-a846-cd2a0f050cbb on 2026-08-18: the backend publishes
    the call, its variant and its arguments, and no findings.
    """

    record_id = f"ctc_probe_call-{suffix}"
    arguments = (
        {"post_id": f"20897279442434707{suffix}"}
        if variant == "x_thread_fetch"
        else {"query": '"Grok CLI"', "limit": "10"}
    )
    payload = {
        "tool_type": "x_search",
        "call_id": f"xs_call-{suffix}",
        "input": json.dumps(arguments),
        "name": variant,
        "id": record_id,
    }
    completion = {key: item for key, item in payload.items() if key != "tool_type"}
    return [
        {"type": "backend_tool_call", "kind": payload},
        {
            "sessionUpdate": "tool_call",
            "toolCallId": record_id,
            "title": "X search:",
            "kind": "search",
            "status": "in_progress",
            "rawInput": {"variant": "XSearch", "backend": True},
            "_meta": {"backend": True},
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": record_id,
            "status": "completed",
            "title": "X search:",
            "rawOutput": completion,
        },
    ]


def test_x_search_trace_pairs_both_variants_into_one_receipt_each() -> None:
    documents = [
        *x_search_documents(variant="x_keyword_search", suffix="0"),
        *x_search_documents(variant="x_semantic_search", suffix="1"),
        *x_search_documents(variant="x_user_search", suffix="2"),
    ]
    assert _tool_names_from_trace(documents) == {"XSearch"}
    receipts = _tool_receipts_from_trace(documents)
    assert [row["call_id"] for row in receipts] == [
        "ctc_probe_call-0",
        "ctc_probe_call-1",
        "ctc_probe_call-2",
    ]
    assert {row["tool_name"] for row in receipts} == {"XSearch"}
    assert all(row["status"] == "completed" for row in receipts)
    assert receipts[0]["query"] == '"Grok CLI"'
    assert receipts[1]["query"] == '"Grok CLI"'
    # Both variants query the same corpus, so their arguments must differ by
    # variant even when the query text is identical.
    assert receipts[0]["arguments_sha256"] != receipts[1]["arguments_sha256"]
    assert all(row["result_sha256"] for row in receipts)
    # The X surface publishes no sources, so no artifact can be derived from it.
    assert (
        list(
            _artifacts_from_trace(
                documents,
                WorkerOutput.from_mapping(empty_output()),
                tool_receipts=receipts,
            )
        )
        == []
    )


def test_x_thread_fetch_reads_a_post_and_still_retains_no_bytes() -> None:
    documents = x_search_documents(variant="x_thread_fetch", suffix="7")
    assert _tool_names_from_trace(documents) == {"XSearch"}
    receipts = _tool_receipts_from_trace(documents)
    assert len(receipts) == 1
    assert receipts[0]["tool_name"] == "XSearch"
    # Reading a named post is still a call receipt, never retained evidence.
    assert (
        list(
            _artifacts_from_trace(
                documents,
                WorkerOutput.from_mapping(empty_output()),
                tool_receipts=receipts,
            )
        )
        == []
    )


@pytest.mark.parametrize(
    ("variant", "dropped"),
    [
        ("x_keyword_search", "query"),
        ("x_user_search", "query"),
        ("x_thread_fetch", "post_id"),
    ],
)
def test_x_search_record_missing_its_argument_is_an_orphan(
    variant: str, dropped: str
) -> None:
    documents = x_search_documents(variant=variant)
    arguments = json.loads(documents[0]["kind"]["input"])
    arguments.pop(dropped)
    documents[0]["kind"]["input"] = json.dumps(arguments)
    with pytest.raises(ProviderError) as captured:
        _tool_receipts_from_trace(documents)
    assert captured.value.code == "TRACE_TOOL_RECEIPT_ORPHAN"


def test_grok_host_plan_tool_does_not_orphan_web_receipts() -> None:
    """Live 2026-08-22 mito session: grok_build todo_write leaked into the
    trace after real X/Web searches. That call is not a WEB tool; skipping it
    keeps the searches. Widening WEB_TOOLS would grant a write surface.
    """

    documents = [
        {
            "type": "tool_completed",
            "tool_name": "todo_write",
            "tool_call_id": "call-928a8bc9-5e99-462b-b01b-8e0ee5f3a93f-0",
        },
        {
            "type": "tool_result",
            "tool_call_id": "call-928a8bc9-5e99-462b-b01b-8e0ee5f3a93f-0",
            "content": "- [in_progress] x-disc: X/social discovery",
        },
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call-928a8bc9-5e99-462b-b01b-8e0ee5f3a93f-0",
            "title": "todo_write",
            "kind": "plan",
            "status": "completed",
            "_meta": {
                "x.ai/tool": {
                    "name": "todo_write",
                    "kind": "plan",
                    "namespace": "grok_build",
                }
            },
        },
        *x_search_documents(variant="x_semantic_search", suffix="1"),
    ]
    names = _tool_names_from_trace(documents)
    assert names == {"XSearch"}
    receipts = _tool_receipts_from_trace(documents)
    assert {row["tool_name"] for row in receipts} == {"XSearch"}
    assert all(row["call_id"] != "call-928a8bc9-5e99-462b-b01b-8e0ee5f3a93f-0" for row in receipts)


def test_unrecognised_x_search_variant_violates_the_tool_policy() -> None:
    documents = x_search_documents()
    documents[0]["kind"]["name"] = "x_dm_read"
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"
    assert "x_dm_read" in str(captured.value)


def test_unrecognised_backend_tool_type_violates_the_tool_policy() -> None:
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "code_execution",
                "id": "ce_call-0",
                "status": "completed",
            },
        }
    ]
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_paper_search_mcp_search_is_skipped_on_web_and_denied_on_none() -> None:
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "mcp",
                "id": "mcp_call-0",
                "status": "completed",
                "name": "search_unpaywall",
                "server": "paper-search-mcp",
            },
        }
    ]
    assert _tool_names_from_trace(documents) == set()
    assert _tool_receipts_from_trace(documents) == []
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents, paper_search_search_allowed=False)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_paper_search_blocked_download_is_skipped_on_web_and_denied_on_none() -> None:
    """Live 2026-08-23 Cursor TRACE: Grok attempted download_with_fallback /
    download_scihub. Sci-Hub stays CLI-denied. download_with_fallback is now
    allowed on WEB but still skipped as a WEB receipt. NONE still fails any
    paper-search action.
    """

    for local in ("download_scihub", "download_with_fallback"):
        documents = [
            {
                "type": "backend_tool_call",
                "kind": {
                    "tool_type": "mcp",
                    "id": "mcp_call-1",
                    "status": "completed",
                    "name": local,
                    "server": "paper-search-mcp",
                },
            },
            {
                "tool_name": f"paper-search-mcp__{local}",
            },
            {
                "sessionUpdate": "tool_call_update",
                "title": f"paper-search-mcp__{local}",
                "kind": "other",
            },
            *x_search_documents(variant="x_semantic_search", suffix=local),
        ]
        assert _tool_names_from_trace(documents) == {"XSearch"}
        receipts = _tool_receipts_from_trace(documents)
        assert {row["tool_name"] for row in receipts} == {"XSearch"}
        with pytest.raises(ProviderError) as captured:
            _tool_names_from_trace(documents, paper_search_search_allowed=False)
        assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_grok_host_mcp_use_tool_does_not_fail_web_trace() -> None:
    """Live 2026-08-23 clinical_handoff / phenotype: Grok wraps MCP as
    ``use_tool``. The substring ``tool`` used to leak it into the unexpected
    set. Skip the wrapper; keep the native X/Web searches. Do not add
    use_tool to WEB_TOOLS.
    """

    documents = [
        {"type": "tool_started", "tool_name": "use_tool"},
        {"type": "permission_requested", "tool_name": "use_tool"},
        {"type": "mcp_tool_call_started", "tool_name": "search_unpaywall"},
        {
            "sessionUpdate": "tool_call",
            "title": "use_tool",
            "kind": "other",
            "name": "use_tool",
            "_meta": {
                "x.ai/tool": {
                    "name": "use_tool",
                    "kind": "use_tool",
                }
            },
        },
        *x_search_documents(variant="x_semantic_search", suffix="use-tool"),
    ]
    names = _tool_names_from_trace(documents)
    assert names == {"XSearch"}
    receipts = _tool_receipts_from_trace(documents)
    assert {row["tool_name"] for row in receipts} == {"XSearch"}


def test_foreign_mcp_server_violates_the_tool_policy() -> None:
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "mcp",
                "id": "mcp_call-2",
                "status": "completed",
                "name": "query",
                "server": "codegraph",
            },
        }
    ]
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_mcptool_search_pattern_is_not_added_to_web_names() -> None:
    names = _tool_names_from_trace(
        [
            {
                "tool_name": "MCPTool(paper-search-mcp__search_pubmed)",
                "call_id": "mcp-search-0",
            }
        ]
    )
    assert names == set()


def test_web_search_named_search_results_json_is_still_websearch() -> None:
    documents = [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "web-search-results-0",
            "title": "Web search:",
            "kind": "search",
            "status": "in_progress",
            "name": "search_results.json",
            "rawInput": {"variant": "WebSearch", "backend": True},
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "web-search-results-0",
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {
                    "type": "search",
                    "query": "official query",
                    "sources": [{"type": "url", "url": "https://example.test/paper"}],
                },
                "id": "web-search-results-0",
                "status": "completed",
            },
        },
    ]
    assert _tool_names_from_trace(documents) == {"WebSearch"}
    receipts = _tool_receipts_from_trace(documents)
    assert {row["tool_name"] for row in receipts} == {"WebSearch"}
    assert receipts[0]["query"] == "official query"


def test_unrecognised_named_tool_is_classified_and_left_outside_every_contract() -> None:
    from research_swarm.provider import WEB_TOOLS

    names = _tool_names_from_trace(
        [{"tool_name": "shell_tool", "call_id": "sh-0", "result": "ok"}]
    )
    assert names == {"shell_tool"}
    assert names - WEB_TOOLS == {"shell_tool"}


def test_trace_with_alias_and_backend_passes_but_other_model_blocks() -> None:
    assert _resolved_model_from_trace(
        [{"requested_model": "grok-4.6", "resolved_model": "grok-4.6-build"}]
    ) == "grok-4.6-build"
    with pytest.raises(ProviderError) as captured:
        _resolved_model_from_trace(
            [{"resolved_model": "grok-4.6-build"}, {"model": "grok-4.5"}]
        )
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"
    assert "sealed backend only" in captured.value.message
    assert "grok-4.5" in captured.value.message


def test_alias_only_trace_is_not_reported_as_a_backend_swap() -> None:
    """Issue #32: grok CLI exits before sampling; the trace has grok-4.6, not grok-4.6-build."""

    with pytest.raises(ProviderError) as captured:
        _resolved_model_from_trace([{"model": "grok-4.6", "modelId": "grok-4.6"}])
    assert captured.value.code == "BLOCKED_MODEL_OR_TRACE"
    message = captured.value.message.casefold()
    assert "grok-4.6" in captured.value.message
    assert "not a backend swap" in message
    assert "may not have started" in message
    assert "sealed backend only" not in captured.value.message


def test_input_too_large_is_not_blocked_model_or_trace(tmp_path: Path) -> None:
    """The live 203/571-source failures were API 400 input_too_large, then a bad reconcile."""

    calls: list[list[str]] = []
    api_error = (
        "Internal error: {\n"
        '  "message": "API error (status 400 Bad Request): invalid-argument: '
        "Failed to start sampling: [input_too_large] Current message "
        '(527318 tokens) exceeds budget (475424 tokens)",\n'
        '  "http_status": 400\n'
        "}"
    )

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if len(command) > 1 and command[1] == "trace":
            raise AssertionError("input_too_large must not reconcile a never-started call")
        return subprocess.CompletedProcess(
            command, 1, json.dumps({"type": "error", "message": api_error}), "Error: " + api_error
        )

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "PROMPT_EXCEEDS_PROVIDER_BUDGET"
    assert captured.value.ambiguous is False
    assert "527318" in captured.value.message
    assert "475424" in captured.value.message
    assert "input_too_large" in captured.value.message
    assert "backend" not in captured.value.message.casefold()
    assert all(len(command) < 2 or command[1] != "trace" for command in calls)


def test_prompt_over_provider_budget_is_rejected_before_grok_cli(tmp_path: Path) -> None:
    from research_swarm.local_sources import MAX_WORKER_PROMPT_BYTES

    def catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return catalog_result(command)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Grok CLI must not be invoked for an over-budget prompt")

    claims = tuple(
        {"claim_id": f"c{index}", "text": "n" * 400}
        for index in range(8_000)
    )
    bound = replace(invocation(tmp_path), known_claims=claims)
    prompt_bytes = len(_build_prompt(bound).encode("utf-8"))
    assert prompt_bytes > MAX_WORKER_PROMPT_BYTES

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "PROMPT_EXCEEDS_PROVIDER_BUDGET"
    assert captured.value.ambiguous is False
    assert str(prompt_bytes) in captured.value.message
    assert "475424" in captured.value.message
    attempt_dir = tmp_path / physical_attempt_slug(bound.attempt_id)
    assert (attempt_dir / "prompt.md").is_file()


def test_trace_tool_receipts_pair_split_calls_and_preserve_same_name_count() -> None:
    documents = [
        {"tool_name": "WebFetch", "call_id": "one", "arguments": {"url": "a"}},
        {"tool_call_id": "one", "result": {"body": "A"}, "status": "completed"},
        {
            "tool_name": "WebFetch",
            "call_id": "two",
            "arguments": {"url": "b"},
            "result": {"body": "B"},
        },
        {
            "tool_name": "WebSearch",
            "call_id": "three",
            "arguments": {"query": "q"},
            "result": ["hit"],
        },
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert [item["call_id"] for item in receipts] == ["one", "two", "three"]
    assert sum(item["tool_name"] == "WebFetch" for item in receipts) == 2
    assert all(item["result_sha256"] for item in receipts)
    assert (
        _tool_receipts_from_trace(
            [{"tool_name": "WebFetch", "call_id": "orphan", "arguments": {"url": "x"}}]
        )
        == []
    )


def test_incomplete_webfetch_does_not_orphan_completed_sibling_receipts() -> None:
    """Live rs_01M2Q6SA0CP2EWHZBENJF66T0M: one WebFetch in a four-call batch
    had identity and no result; failing the whole trace discarded 8 turns.
    """

    documents = [
        {
            "tool_name": "WebSearch",
            "call_id": "s1",
            "arguments": {"query": "q"},
            "result": ["hit"],
        },
        {
            "tool_name": "WebFetch",
            "call_id": "f1",
            "arguments": {"url": "https://a.test"},
            "result": {"body": "A"},
        },
        {
            "tool_name": "WebFetch",
            "call_id": "f2",
            "arguments": {"url": "https://b.test"},
        },
        {
            "tool_name": "WebFetch",
            "call_id": "f3",
            "arguments": {"url": "https://c.test"},
            "result": {"body": "C"},
        },
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert [item["call_id"] for item in receipts] == ["s1", "f1", "f3"]
    assert all(item["result_sha256"] for item in receipts)


def test_grok_1_trace_shape_pairs_five_searches_and_three_fetches_without_metadata_counts() -> None:
    documents: list[dict[str, Any]] = []
    search_ids = [f"ws-real-{index}" for index in range(5)]
    for index, call_id in enumerate(search_ids):
        query = f"official query {index}"
        # Chat history is an aggregate display projection and can contain a
        # different source set from the canonical per-call update.
        documents.append(
            {
                "type": "backend_tool_call",
                "kind": {
                    "tool_type": "web_search",
                    "action": {
                        "type": "search",
                        "query": query,
                        "sources": [
                            {"type": "url", "url": f"https://aggregate.test/{index}"},
                            {"type": "url", "url": "https://aggregate.test/shared"},
                        ],
                    },
                    "id": call_id,
                    "status": "completed",
                },
            }
        )

    fetch_ids = [f"fetch-real-{index}" for index in range(3)]
    fetch_urls = [f"https://official.test/{index}" for index in range(3)]
    documents.extend(
        [
            {
                "type": "assistant",
                "tool_calls": [
                    {
                        "id": call_id,
                        "name": "web_fetch",
                        "arguments": json.dumps({"url": url}),
                    }
                    for call_id, url in zip(fetch_ids, fetch_urls, strict=True)
                ],
            },
            *[
                {
                    "type": "tool_result",
                    "tool_call_id": call_id,
                    "content": f"retained result {index}",
                }
                for index, call_id in enumerate(fetch_ids)
            ],
        ]
    )
    for call_id in fetch_ids:
        documents.extend(
            [
                {"type": "tool_started", "tool_name": "web_fetch"},
                {"type": "permission_requested", "tool_name": "web_fetch"},
                {
                    "type": "tool_completed",
                    "tool_name": "web_fetch",
                    "tool_call_id": call_id,
                    "outcome": "success",
                },
            ]
        )
    documents.append(
        {
            "params": {
                "update": {
                    "_meta": {
                        "x.ai": {
                            "tool": {"name": "web_fetch", "kind": "web_fetch"}
                        }
                    }
                }
            }
        }
    )
    for index, call_id in enumerate(search_ids):
        sources = (
            []
            if index == 4
            else [{"type": "url", "url": f"https://result.test/{index}"}]
        )
        documents.extend(
            [
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": call_id,
                    "title": "Web search:",
                    "kind": "search",
                    "status": "in_progress",
                    "rawInput": {"variant": "WebSearch", "backend": True},
                },
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": call_id,
                    "status": "completed",
                    "title": "Web search:",
                    "rawOutput": {
                        "action": {
                            "type": "search",
                            "query": f"official query {index}",
                            "sources": sources,
                        },
                        "id": call_id,
                        "status": "completed",
                    },
                },
            ]
        )

    output_mapping = empty_output(
        sources=[
            {
                "source_id": f"official-{index}",
                "parent_source_id": None,
                "kind": "material",
                "url": url,
                "title": f"official {index}",
                "publisher": "publisher",
                "authority": "primary_publisher",
                "scope": "about_source_content",
                "observed_at": "2026-08-14",
                "access_state": "retrieved",
                "exact_gap": None,
            }
            for index, url in enumerate(fetch_urls)
        ]
    )
    parsed_output = _parse_worker_output(
        json.dumps({"structuredOutput": output_mapping})
    )
    assert parsed_output == output_mapping

    assert _tool_names_from_trace(documents) == {"WebSearch", "WebFetch"}
    receipts = _tool_receipts_from_trace(documents)
    assert sum(row["tool_name"] == "WebSearch" for row in receipts) == 5
    assert sum(row["tool_name"] == "WebFetch" for row in receipts) == 3
    assert all(row["result_sha256"] for row in receipts)
    assert not any(row["call_id"].startswith("tool:") for row in receipts)
    empty_search = next(row for row in receipts if row["call_id"] == search_ids[-1])
    assert empty_search["result_sha256"] == hashlib.sha256(b"[]").hexdigest()

    artifacts = list(
        _artifacts_from_trace(
            documents,
            WorkerOutput.from_mapping(parsed_output),
            tool_receipts=receipts,
        )
    )
    assert {artifact.tool_call_id for artifact in artifacts} == set(fetch_ids)


def test_grok_native_search_malformed_shapes_fail_closed() -> None:
    malformed = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "web_search",
                "action": {"type": "search", "query": "q", "sources": []},
                "id": "search-incomplete",
                "status": "in_progress",
            },
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "search-no-result",
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {"type": "search", "query": "q"},
                "id": "search-no-result",
                "status": "completed",
            },
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "search-one",
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {"type": "search", "query": "q", "sources": []},
                "id": "search-two",
                "status": "completed",
            },
        },
    ]
    incomplete_history, *fail_closed = malformed
    assert _tool_receipts_from_trace([incomplete_history]) == []
    for document in fail_closed:
        with pytest.raises(ProviderError) as captured:
            _tool_receipts_from_trace([document])
        assert captured.value.code == "TRACE_TOOL_RECEIPT_ORPHAN"


def test_grok_native_search_incomplete_history_defers_to_completion_update() -> None:
    call_id = "search-paired"
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "web_search",
                "action": {"type": "search", "query": "q", "sources": []},
                "id": call_id,
                "status": "in_progress",
            },
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {
                    "type": "search",
                    "query": "official query",
                    "sources": [{"url": "https://example.com/paired"}],
                },
                "id": call_id,
                "status": "completed",
            },
        },
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert len(receipts) == 1
    assert receipts[0]["call_id"] == call_id
    assert receipts[0]["tool_name"] == "WebSearch"


def test_grok_native_search_open_page_is_a_bound_websearch_result() -> None:
    call_id = "search-open-page"
    documents = [
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {
                    "type": "open_page",
                    "url": "https://example.com/opened",
                },
                "id": call_id,
                "status": "completed",
            },
        },
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert len(receipts) == 1
    assert receipts[0]["call_id"] == call_id
    assert receipts[0]["tool_name"] == "WebSearch"

    empty_url = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "search-open-empty",
        "status": "completed",
        "title": "Web search:",
        "rawOutput": {
            "action": {"type": "open_page", "url": "  "},
            "id": "search-open-empty",
            "status": "completed",
        },
    }
    with pytest.raises(ProviderError) as captured:
        _tool_receipts_from_trace([empty_url])
    assert captured.value.code == "TRACE_TOOL_RECEIPT_ORPHAN"


def test_grok_native_search_find_in_page_is_a_bound_websearch_result() -> None:
    call_id = "search-find-in-page"
    documents = [
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "title": "Web search:",
            "rawOutput": {
                "action": {
                    "type": "find_in_page",
                    "url": "https://example.com/opened",
                    "pattern": "Dependabot|lockfile|automated",
                },
                "id": call_id,
                "status": "completed",
            },
        },
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert len(receipts) == 1
    assert receipts[0]["call_id"] == call_id
    assert receipts[0]["tool_name"] == "WebSearch"

    empty_url = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "search-find-empty-url",
        "status": "completed",
        "title": "Web search:",
        "rawOutput": {
            "action": {
                "type": "find_in_page",
                "url": "  ",
                "pattern": "Dependabot",
            },
            "id": "search-find-empty-url",
            "status": "completed",
        },
    }
    with pytest.raises(ProviderError) as captured:
        _tool_receipts_from_trace([empty_url])
    assert captured.value.code == "TRACE_TOOL_RECEIPT_ORPHAN"

    empty_pattern = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "search-find-empty-pattern",
        "status": "completed",
        "title": "Web search:",
        "rawOutput": {
            "action": {
                "type": "find_in_page",
                "url": "https://example.com/opened",
                "pattern": "  ",
            },
            "id": "search-find-empty-pattern",
            "status": "completed",
        },
    }
    with pytest.raises(ProviderError) as captured:
        _tool_receipts_from_trace([empty_pattern])
    assert captured.value.code == "TRACE_TOOL_RECEIPT_ORPHAN"


def test_artifact_parser_ignores_idless_metadata_but_rejects_explicit_unmatched_fetch() -> None:
    output = WorkerOutput.from_mapping(empty_output())
    idless = [{"type": "tool_started", "tool_name": "web_fetch"}]
    assert list(_artifacts_from_trace(idless, output, tool_receipts=[])) == []

    with pytest.raises(ProviderError) as captured:
        list(
            _artifacts_from_trace(
                [
                    {
                        "name": "web_fetch",
                        "id": "unmatched-fetch",
                        "arguments": {"url": "https://official.test/unmatched"},
                    }
                ],
                output,
                tool_receipts=[
                    {
                        "call_id": "different-fetch",
                        "tool_name": "WebFetch",
                    }
                ],
            )
        )
    assert captured.value.code == "TRACE_ARTIFACT_RECEIPT_MISSING"


@pytest.mark.parametrize("outcome", ["success", "error"])
def test_artifact_parser_ignores_payloadless_completion_telemetry(outcome: str) -> None:
    output = WorkerOutput.from_mapping(empty_output())
    documents = [{
        "type": "tool_completed",
        "tool_name": "web_fetch",
        "tool_call_id": "telemetry-only-call",
        "duration_ms": 123,
        "outcome": outcome,
    }]
    assert _tool_receipts_from_trace(documents) == []
    assert list(_artifacts_from_trace(documents, output, tool_receipts=[])) == []


@pytest.mark.parametrize("payload_key", [
    "arguments", "args", "input", "url", "request_url", "requestUrl",
    "result", "output", "content",
])
def test_completion_telemetry_with_payload_still_requires_receipt(payload_key: str) -> None:
    output = WorkerOutput.from_mapping(empty_output())
    documents = [{
        "type": "tool_completed",
        "tool_name": "web_fetch",
        "tool_call_id": "unbound-call",
        payload_key: "payload",
    }]
    with pytest.raises(ProviderError) as captured:
        list(_artifacts_from_trace(documents, output, tool_receipts=[{
            "call_id": "different-call", "tool_name": "WebFetch",
        }]))
    assert captured.value.code == "TRACE_ARTIFACT_RECEIPT_MISSING"


def test_default_grok_binary_pin_records_the_validated_release() -> None:
    from research_swarm.grok_isolation import (
        DEFAULT_GROK_BINARY_PIN,
        SUPERSEDED_GROK_BINARY_PINS,
    )

    assert DEFAULT_GROK_BINARY_PIN.version == "1.0.46"
    assert DEFAULT_GROK_BINARY_PIN.build == "2765805b9442"
    assert DEFAULT_GROK_BINARY_PIN.channel == "stable"
    assert (
        DEFAULT_GROK_BINARY_PIN.sha256
        == "e09c0893cee4850a569bd90e7aed956ea503b34f551637d58187ca4dfb931611"
    )
    superseded = {
        (pin.version, pin.build, pin.channel, pin.sha256)
        for pin in SUPERSEDED_GROK_BINARY_PINS
    }
    assert (
        "1.0.5",
        "5115b46bc9",
        "stable",
        "4b924daa801663ea20e96382408b1f2b5ba39efad62c14d20d88618a9eb0be64",
    ) in superseded


def test_camel_and_snake_structured_output_wrappers_cannot_disagree() -> None:
    with pytest.raises(ProviderError) as captured:
        _parse_worker_output(
            json.dumps(
                {
                    "structuredOutput": empty_output(summary="camel"),
                    "structured_output": empty_output(summary="snake"),
                }
            )
        )
    assert captured.value.code == "WORKER_OUTPUT_AMBIGUOUS"


def test_trace_resource_envelope_blocks_member_count_and_uncompressed_size() -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for index in range(2):
            content = b"{}"
            info = tarfile.TarInfo(f"trace/{index}.json")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    with pytest.raises(ProviderError) as count:
        _read_trace_documents(
            raw.getvalue(), envelope=ResourceEnvelope(max_trace_members=1)
        )
    assert count.value.code == "BLOCKED_RESOURCE_ENVELOPE"
    with pytest.raises(ProviderError) as size:
        _read_trace_documents(
            raw.getvalue(), envelope=ResourceEnvelope(max_trace_uncompressed_bytes=1)
        )
    assert size.value.code == "BLOCKED_RESOURCE_ENVELOPE"


def test_html_retention_preserves_raw_and_exact_canonical_quote(tmp_path: Path) -> None:
    from research_swarm.provider import ProviderArtifact

    html = b"<html><style>hidden{}</style><body><h1>Policy</h1><p>Exact official sentence.</p></body></html>"
    store = RetentionStore(tmp_path)
    retained = store.retain(
        ProviderArtifact(
            source_id="official",
            url="https://example.test/policy",
            media_type="text/html; charset=utf-8",
            raw_bytes=html,
        )
    )
    assert (tmp_path / retained.raw_path).read_bytes() == html
    assert (tmp_path / retained.canonical_path).read_text(encoding="utf-8") == (
        "Policy\nExact official sentence.\n"
    )
    citation = store.verify_citation(retained, quote="Exact official sentence.")
    assert citation["locator"] == {"line_start": 2, "line_end": 2}
    assert store.verify(retained) is True


def test_retention_honors_declared_charset_and_seals_utf8_projection(
    tmp_path: Path,
) -> None:
    from research_swarm.provider import ProviderArtifact

    store = RetentionStore(tmp_path)
    retained = store.retain(
        ProviderArtifact(
            source_id="latin-document",
            url="https://example.test/latin",
            media_type="text/plain; charset=iso-8859-1",
            raw_bytes="información oficial".encode("iso-8859-1"),
            payload_kind="host_http_response",
            raw_http_response_verified=True,
        )
    )
    assert retained.media_type == "text/plain"
    assert store.retained_text(retained) == "información oficial\n"
    assert store.verify(retained)


def test_pdf_page_locator_is_reproducible_and_wrong_page_fails(tmp_path: Path) -> None:
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)
    # pypdf cannot author visible text; patch extraction for a deterministic
    # two-page PDF projection while retaining/verifying the actual PDF bytes.
    pdf = io.BytesIO()
    writer.write(pdf)
    from unittest.mock import patch

    class Page:
        def __init__(self, text: str) -> None:
            self.value = text

        def extract_text(self) -> str:
            return self.value

    class Reader:
        pages = [Page("First page text."), Page("Second page exact quote.")]

    store = RetentionStore(tmp_path)
    with patch("research_swarm.retention.PdfReader", return_value=Reader()):
        retained = store.retain(
            __import__("research_swarm.provider", fromlist=["ProviderArtifact"]).ProviderArtifact(
                source_id="paper",
                url="https://example.test/paper.pdf",
                media_type="application/pdf",
                raw_bytes=pdf.getvalue(),
            )
        )
    citation = store.verify_citation(retained, quote="Second page exact quote.")
    assert citation["locator"]["page"] == 2
    with pytest.raises(RetentionError) as wrong:
        store.verify_citation(
            retained,
            quote="Second page exact quote.",
            locator={**citation["locator"], "page": 1},
        )
    assert wrong.value.code == "CITATION_PAGE_MISMATCH"
    assert store.verify(retained)


def test_ambiguous_quote_and_unverified_artifact_fail_closed(tmp_path: Path) -> None:
    from research_swarm.provider import ProviderArtifact

    store = RetentionStore(tmp_path)
    retained = store.retain(
        ProviderArtifact(
            source_id="duplicate",
            url="https://example.test/duplicate",
            media_type="text/plain",
            raw_bytes=b"same\nsame\n",
        )
    )
    with pytest.raises(RetentionError) as captured:
        store.verify_citation(retained, quote="same")
    assert captured.value.code == "CITATION_QUOTE_AMBIGUOUS"
    with pytest.raises(RetentionError) as unverified:
        store.retain(
            ProviderArtifact(
                source_id="unverified",
                url="https://example.test/no-trace",
                media_type="text/plain",
                raw_bytes=b"bytes",
                trace_verified=False,
            )
        )
    assert unverified.value.code == "UNVERIFIED_PROVIDER_ARTIFACT"


def test_policy_canonical_url_drops_fragment_and_blocks_nested_gold() -> None:
    assert canonical_url("HTTPS://Example.TEST/path/#section") == "https://example.test/path"
    with pytest.raises(PolicyViolation):
        reject_prefilled_fields({"constraints": [{"gold_facts": ["answer"]}]})
