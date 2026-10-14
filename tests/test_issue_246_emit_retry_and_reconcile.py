"""Issue #246: emit-from-retrieved prompts, and reconcile before a lens is lost.

The emit retry on rs_01M4D4HG2H2R726ZTWJQNJ6RFW carried the peer ledger and
landed at 1_062_236 bytes, under the provider budget and large enough for the
session to compact away the retrieved URLs. A later watchdog
(PROVIDER_INVOCATION_AMBIGUOUS) stored a reconciled receipt and still marked
the lens lost with no retrieved URLs on the ledger.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from research_swarm.controller import (
    EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION,
    ResearchController,
)
from research_swarm.provider import (
    EMIT_FROM_RETRIEVED_PROMPT_BYTES,
    EMIT_FROM_RETRIEVED_PROMPT_PREFIX,
    ProviderError,
    ProviderInvocation,
    ScriptedProvider,
    _build_prompt,
)
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from tests.test_client_selected_controller import (
    _hollow_envelope,
    _librarian_envelope,
    _lookup,
    _member_from_snapshot,
)
from tests.test_dynamic_controller import output, profile_sink, request
from tests.test_issue_235_retry_prompt_budget import _ledger, _payload
from tests.test_runtime_contract_policy import invocation
from tests.test_specialist_profiles import profile as candidate_profile

_PRIOR_URL = "https://example.com/already-retrieved"
_RECONCILED_URL = "https://example.com/reconciled-session"
_QUOTE = "The official policy names the current pipeline architecture."


def _emit_invocation(tmp_path: Path, *, count: int) -> ProviderInvocation:
    claims, sources, dispositions = _ledger(count)
    base = invocation(tmp_path)
    return ProviderInvocation(
        run_id=base.run_id,
        attempt_id="attempt:branch:roster:example:3",
        session_id=base.session_id,
        branch=dict(base.branch),
        request=dict(base.request),
        known_claims=claims,
        known_sources=sources,
        current_dispositions=dispositions,
        incomplete_retry=True,
        retry_instruction=EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION,
        seeded_source_urls=(_PRIOR_URL,),
        trace_dir=tmp_path,
    )


def test_emit_instruction_matches_the_provider_prefix() -> None:
    assert EMPTY_RETRY_FROM_RETRIEVED_INSTRUCTION.startswith(
        EMIT_FROM_RETRIEVED_PROMPT_PREFIX
    )


def test_emit_from_retrieved_drops_the_peer_ledger(tmp_path: Path) -> None:
    bound = _emit_invocation(tmp_path, count=800)
    kept = ProviderInvocation(
        run_id=bound.run_id,
        attempt_id=bound.attempt_id,
        session_id=bound.session_id,
        branch=dict(bound.branch),
        request=dict(bound.request),
        known_claims=bound.known_claims,
        known_sources=bound.known_sources,
        current_dispositions=bound.current_dispositions,
        incomplete_retry=True,
        retry_instruction="This lens stopped without using tools.",
        seeded_source_urls=bound.seeded_source_urls,
        trace_dir=tmp_path,
    )
    kept_prompt = _build_prompt(kept)
    assert len(kept_prompt.encode("utf-8")) > EMIT_FROM_RETRIEVED_PROMPT_BYTES
    assert _payload(kept_prompt)["known_claims"]

    prompt = _build_prompt(bound)
    encoded = len(prompt.encode("utf-8"))
    assert encoded <= EMIT_FROM_RETRIEVED_PROMPT_BYTES
    assert encoded < len(kept_prompt.encode("utf-8"))
    body = _payload(prompt)
    assert not body.get("known_claims")
    assert not body.get("known_sources")
    assert not body.get("current_dispositions")
    assert _PRIOR_URL in prompt
    recorded = body["prompt_trim"]
    assert recorded["limit_bytes"] == EMIT_FROM_RETRIEVED_PROMPT_BYTES
    assert recorded["reason"] == "emit_from_retrieved"
    dropped = {row["section"]: row for row in recorded["sections"]}
    for name in ("known_sources", "current_dispositions", "known_claims"):
        assert dropped[name]["before_bytes"] > 0
        assert dropped[name]["after_count"] == 0
        assert dropped[name]["after_bytes"] == 0


def _run_panel(tmp_path: Path, *, suffix: str, red_steps: list[Any]):
    librarian = candidate_profile(
        profile_id=f"fixture-librarian-{suffix}",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id=f"fixture-red-team-{suffix}",
        capability="ADVERSARIAL_CHECK",
    )
    roster = build_roster(
        roster_id=f"offline-{suffix}",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="Fixture panel for ambiguous reconciliation.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    queue = list(red_steps)
    holder: dict[str, ScriptedProvider] = {}

    def script(invocation):
        branch_id = invocation.branch["branch_id"]
        if branch_id == "branch:roster:librarian":
            return _librarian_envelope(
                "https://example.com/librarian",
                _QUOTE,
                source_id="lib-lead",
            )
        item = queue.pop(0)
        if item == "ambiguous":
            _stash_reconciled_receipt(holder["provider"], invocation.session_id)
            raise _ambiguous()
        return item

    provider = ScriptedProvider(script)
    holder["provider"] = provider
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), f"run-client-selected-{suffix}", roster=roster)
    return result, provider


def _retrieved_empty(url: str) -> dict[str, Any]:
    return {
        "output": output(
            stop_reason="tooling",
            summary="Retrieved pages and did not emit.",
        ),
        "tool_receipts": [
            {
                "call_id": "call-prior",
                "tool_name": "WebSearch",
                "arguments_sha256": "a" * 64,
                "result_sha256": "b" * 64,
                "status": "completed",
                "result_urls": [url],
            }
        ],
        "num_turns": 2,
        "cli_stop_reasons": ["end_turn"],
    }


def _stash_reconciled_receipt(provider: ScriptedProvider, session_id: str) -> None:
    prior = provider.receipts.get(session_id)
    if prior is None:
        prior = replace(
            next(iter(provider.receipts.values())),
            session_id=session_id,
            attempt_id="reconciled",
        )
    provider.receipts[session_id] = replace(
        prior,
        tool_receipts=(
            {
                "call_id": "call-reconciled",
                "tool_name": "WebFetch",
                "arguments_sha256": "c" * 64,
                "result_sha256": "d" * 64,
                "status": "completed",
                "result_urls": [_RECONCILED_URL],
            },
        ),
    )


def _ambiguous() -> ProviderError:
    return ProviderError(
        "PROVIDER_INVOCATION_AMBIGUOUS",
        "Grok watchdog expired and its process tree was terminated; reconcile "
        "the preassigned session before retrying",
        ambiguous=True,
    )


def _urls_for(result, branch_id: str) -> set[str]:
    return {
        str(row.get("url"))
        for row in result.sources
        if str(row.get("branch_id") or "") == branch_id and row.get("url")
    }


def _reconciliation(result, branch_id: str) -> dict[str, Any]:
    attempt = next(
        item
        for item in result.attempts
        if item.branch_id == branch_id
        and (item.outcome or {}).get("code") == "PROVIDER_INVOCATION_AMBIGUOUS"
    )
    recorded = (attempt.outcome or {}).get("reconciliation")
    assert isinstance(recorded, dict)
    return recorded


def test_ambiguous_reconciles_and_retries_emit_before_the_lens_is_lost(
    tmp_path: Path,
) -> None:
    result, provider = _run_panel(
        tmp_path,
        suffix="issue-246-retry",
        red_steps=[
            _retrieved_empty(_PRIOR_URL),
            "ambiguous",
            _librarian_envelope(
                "https://example.com/emitted-after-reconcile",
                _QUOTE,
                source_id="fetched",
                claim_id="retry-policy",
            ),
        ],
    )
    branch_id = "branch:roster:red-team"
    red = next(branch for branch in result.branches if branch.branch_id == branch_id)
    assert red.status == "MERGED"
    assert not any(row.get("branch_id") == branch_id for row in result.failed_branches)
    recorded = _reconciliation(result, branch_id)
    assert recorded["consulted"] is True
    assert recorded["reconciled"] is True
    assert recorded["recorded_before_lost"] is True
    assert recorded["sources_kept"] >= 2
    urls = _urls_for(result, branch_id)
    assert _PRIOR_URL in urls
    assert _RECONCILED_URL in urls
    emit = [
        item
        for item in provider.invocations
        if item.branch["branch_id"] == branch_id
        and str(item.retry_instruction or "").startswith(
            EMIT_FROM_RETRIEVED_PROMPT_PREFIX
        )
    ]
    assert emit
    assert len(_build_prompt(emit[-1]).encode("utf-8")) <= EMIT_FROM_RETRIEVED_PROMPT_BYTES


def test_ambiguous_at_the_cap_keeps_urls_before_the_lens_is_lost(
    tmp_path: Path,
) -> None:
    result, _provider = _run_panel(
        tmp_path,
        suffix="issue-246-cap",
        red_steps=[
            _retrieved_empty(_PRIOR_URL),
            *[_hollow_envelope("tooling") for _ in range(3)],
            "ambiguous",
        ],
    )
    branch_id = "branch:roster:red-team"
    red = next(branch for branch in result.branches if branch.branch_id == branch_id)
    assert red.status == "BLOCKED"
    assert _PRIOR_URL in _urls_for(result, branch_id)
    assert _RECONCILED_URL in _urls_for(result, branch_id)
    recorded = _reconciliation(result, branch_id)
    assert recorded["consulted"] is True
    assert recorded["recorded_before_lost"] is True
    assert recorded["sources_kept"] >= 2
    lost = [
        row for row in result.failed_branches if row.get("branch_id") == branch_id
    ]
    assert lost
    assert lost[-1]["code"] == "PROVIDER_INVOCATION_AMBIGUOUS"
    assert "explicit authorization" not in str(red.next_possible_step or "")
    assert "explicit authorization" not in str(red.stop_reason or "")
    assert result.state == "COMPLETED"
    assert sum(1 for item in result.attempts if item.branch_id == branch_id) == 5
