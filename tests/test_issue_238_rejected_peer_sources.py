"""Issue #238: a rejected peer attempt must not feed the next retry.

A lens can append sources and then fail SOURCE_PARENT_MISSING on a later
row in the same batch. Those partial nodes are not merged. A sibling retry
built afterwards must not carry their source ids, and those ids must not
remain as parents on the run ledger.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.provider import _build_prompt
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_dynamic_controller import artifact, claim, output, source

REJECTED_CHILD_URL = "https://example.test/rejected-child"
REJECTED_LEAD_URL = "https://example.test/rejected-lead"
REJECTED_ORPHAN_URL = "https://example.test/rejected-orphan"
PEER_CHILD_URL = "https://example.test/peer-child"
PEER_LEAD_URL = "https://example.test/peer-lead"
PEER_ORPHAN_URL = "https://example.test/peer-orphan"
RETRYING_URL = "https://example.test/retrying-lens"
REPAIRED_URL = "https://example.test/rejected-lens-repaired"
RETRYING_QUOTE = "The retrying lens merged its own retrieved page."
REJECTED_ATTEMPT_MARK = "branch:roster:librarian:1"


def _partial_then_orphan_envelope(
    *,
    child_url: str,
    lead_url: str,
    orphan_url: str,
    ghost_parent: str,
) -> dict:
    """A batch that appends two sources, then raises on a missing parent."""

    return {
        "output": output(
            sources=[
                source(
                    "child",
                    child_url,
                    parent="lead-kept",
                    kind="material",
                    authority="primary_repository",
                    scope="about_the_world",
                    access_state="retrieved",
                ),
                source("lead-kept", lead_url, kind="lead"),
                source(
                    "orphan",
                    orphan_url,
                    parent=ghost_parent,
                    kind="material",
                    authority="primary_repository",
                    scope="about_the_world",
                    access_state="retrieved",
                ),
            ],
            claims=[
                claim("child-claim", "child", f"Page {child_url}.", f"Page {child_url}."),
                claim("orphan-claim", "orphan", f"Page {orphan_url}.", f"Page {orphan_url}."),
            ],
        ),
        "artifacts": [
            artifact("child", child_url, f"Page {child_url}."),
            artifact("orphan", orphan_url, f"Page {orphan_url}."),
        ],
        "num_turns": 2,
    }


def test_retry_prompt_omits_source_ids_from_a_rejected_peer_attempt(
    tmp_path: Path,
) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="rejected-peer-sources",
        script={
            "branch:roster:librarian": [
                _partial_then_orphan_envelope(
                    child_url=REJECTED_CHILD_URL,
                    lead_url=REJECTED_LEAD_URL,
                    orphan_url=REJECTED_ORPHAN_URL,
                    ghost_parent="src:ghost-parent",
                ),
                _librarian_envelope(
                    REPAIRED_URL,
                    "The rejected lens repaired its own graph.",
                    source_id="repaired",
                    claim_id="repaired-claim",
                ),
            ],
            "branch:roster:red-team": [
                _partial_then_orphan_envelope(
                    child_url=PEER_CHILD_URL,
                    lead_url=PEER_LEAD_URL,
                    orphan_url=PEER_ORPHAN_URL,
                    ghost_parent="src:other-ghost",
                ),
                _librarian_envelope(
                    RETRYING_URL,
                    RETRYING_QUOTE,
                    source_id="kept",
                    claim_id="kept-claim",
                ),
            ],
        },
    )

    librarian_attempts = [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:librarian"
    ]
    assert librarian_attempts[0].outcome["code"] == "SOURCE_PARENT_MISSING"
    red_retries = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:red-team"
        and invocation.incomplete_retry
    ]
    assert len(red_retries) == 1
    prompt = _build_prompt(red_retries[0])
    assert REJECTED_ATTEMPT_MARK not in prompt
    assert REJECTED_CHILD_URL not in prompt
    assert REJECTED_LEAD_URL not in prompt
    assert REJECTED_ORPHAN_URL not in prompt
    leaked = [
        row
        for row in result.sources
        if row.get("url") in {REJECTED_CHILD_URL, REJECTED_LEAD_URL, REJECTED_ORPHAN_URL}
        or REJECTED_ATTEMPT_MARK in str(row.get("source_id"))
        or REJECTED_ATTEMPT_MARK in str(row.get("parent_source_id") or "")
    ]
    assert leaked == []
    assert any(row.get("url") == RETRYING_URL for row in result.sources)
    assert any(item["text"] == RETRYING_QUOTE for item in result.claims)
    assert any(row.get("url") == REPAIRED_URL for row in result.sources)
