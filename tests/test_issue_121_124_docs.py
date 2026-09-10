"""Issue #121 / #124: docs state the replay derivation and declared offline intent.

Both entries make a claim about code that lives outside docs/. Each prose
assertion is paired with the behaviour it describes, so the documentation
cannot drift away from the engine without a red test. PR127 documented the
pre-#124 attachment inference; these assertions pin the replacement contract.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.tool_policy import applied_native_tools, resolve_allowed_native_tools

REPO = Path(__file__).resolve().parents[1]
TROUBLESHOOTING = REPO / "docs" / "TROUBLESHOOTING.md"
OPERATING_MODEL = REPO / "docs" / "operating-model.md"
TEMPLATE_MD = REPO / "templates" / "research-request.template.md"
REPLAY_SCRIPT = REPO / "scripts" / "replay_sealed_run.py"


def test_troubleshooting_documents_replay_as_a_derivation() -> None:
    guide = TROUBLESHOOTING.read_text(encoding="utf-8")
    assert "## Replay output is a derivation, not the original retention" in guide
    section = guide.split(
        "## Replay output is a derivation, not the original retention", 1
    )[1].split("\n## ", 1)[0]
    # The extra repair step that only the script has.
    assert "mark_unfrozen_packets" in section
    assert "scripts/replay_sealed_run.py:280" in section
    assert "scripts/replay_sealed_run.py:492" in section
    # The live finalizer that stops one step earlier.
    assert "research_swarm/service.py:2391" in section
    # The honest consequence.
    assert "reprocessing" in section.casefold()


def test_troubleshooting_marks_derived_from_seal_as_not_implemented() -> None:
    guide = TROUBLESHOOTING.read_text(encoding="utf-8")
    section = guide.split(
        "## Replay output is a derivation, not the original retention", 1
    )[1].split("\n## ", 1)[0]
    assert "derived_from_seal" in section
    # Honesty guard: the field is expected behaviour from #121, not shipped code.
    # If it ever lands, this section must stop calling it absent.
    assert "derived_from_seal" not in REPLAY_SCRIPT.read_text(encoding="utf-8"), (
        "derived_from_seal now exists in the replay script; rewrite the "
        "TROUBLESHOOTING section to describe it as implemented."
    )
    assert "#121" in section


def test_request_template_states_the_attachment_offline_rule() -> None:
    guide = TEMPLATE_MD.read_text(encoding="utf-8")
    assert "seed_urls" in guide
    assert "NONE" in guide
    assert "retrieval" in guide
    assert "--retrieval" in guide
    assert "research_swarm/controller.py:1584" in guide
    assert "#124" in guide
    # PR127 documented the pre-#124 inference as current. The engine no
    # longer infers NONE from attachments outside BATCHES.
    assert "is forced onto the `NONE` tool contract" not in guide


def test_operating_model_scopes_the_none_inference_beyond_batches() -> None:
    guide = OPERATING_MODEL.read_text(encoding="utf-8")
    assert "research_swarm/controller.py:1584" in guide
    assert "retrieval" in guide
    assert "applied_native_tools" in guide
    # BATCHES still infers NONE per lot; outside BATCHES the dispatch is
    # declared. The old citation (controller.py:1576) named the inference.
    assert "is forced onto `NONE`" not in guide


def test_tool_policy_allow_cannot_restore_search_on_the_none_contract() -> None:
    """The behaviour the template and operating-model paragraphs describe."""

    policy = {"allow": ["WebSearch", "WebFetch", "XSearch"]}
    assert resolve_allowed_native_tools("NONE", policy) == frozenset()
    assert resolve_allowed_native_tools("WEB", policy) == frozenset(
        {"WebSearch", "WebFetch", "XSearch"}
    )
    # Observed regression: applied_native_tools(policy) with no receipts
    # used to assume WEB and name tools a NONE run never received.
    assert applied_native_tools(policy) == []
    assert (
        applied_native_tools(policy, provider_receipts=[{"tool_contract": "NONE"}])
        == []
    )
    assert applied_native_tools(
        policy, provider_receipts=[{"tool_contract": "WEB"}]
    ) == ["WebSearch", "WebFetch", "XSearch"]
