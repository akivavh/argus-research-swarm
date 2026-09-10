"""Issue #123 (2): compiler routing explanations report actual selection.

Unchosen frozen modes must not be described as failing topology invariants
when those modes were never evaluated — especially under CLIENT_SELECTED.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.contracts.compiler import compile_shared_contract
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)

COMPILER_PATH = Path(__file__).resolve().parents[1] / "research_swarm" / "contracts" / "compiler.py"
FABRICATED_INVARIANT = "did not satisfy the active topology invariants"


def _two_member_clean_result(tmp_path: Path, *, suffix: str):
    url = f"https://example.test/{suffix}-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = f"https://example.test/{suffix}-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
        script={
            "branch:roster:librarian": [
                _librarian_envelope(url, quote, source_id="official", claim_id="policy")
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    sibling_quote,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    return result


def test_compiler_source_does_not_synthesize_invariant_failures() -> None:
    text = COMPILER_PATH.read_text(encoding="utf-8")
    assert FABRICATED_INVARIANT not in text


def test_troubleshooting_documents_honest_discarded_alternatives() -> None:
    guide = (
        Path(__file__).resolve().parents[1] / "docs" / "TROUBLESHOOTING.md"
    ).read_text(encoding="utf-8")
    section = guide.split("### router_decision.discarded_alternatives", 1)[1].split(
        "\n### ", 1
    )[0]
    collapsed = " ".join(section.split())
    assert "CLIENT_SELECTED" in collapsed
    assert FABRICATED_INVARIANT not in collapsed
    assert "compiler does not write that an unchosen mode" in collapsed


def test_client_selected_discarded_alternatives_report_selection_not_invariants(
    tmp_path: Path,
) -> None:
    result = _two_member_clean_result(tmp_path, suffix="issue123-routing")
    assert result.selection_mode == "CLIENT_SELECTED"
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    decision = contract.document["router_decision"]
    assert decision["why_selected"] == result.route_reason
    assert decision["mode"] == "ADAPTIVE_PROFESSIONAL_PANEL"
    alternatives = decision["discarded_alternatives"]
    assert {row["mode"] for row in alternatives} == {
        "SINGLE",
        "HOMOGENEOUS_BATCHES",
    }
    for row in alternatives:
        assert FABRICATED_INVARIANT not in row["reason"]
        assert "CLIENT_SELECTED" in row["reason"]
        assert "not evaluated" in row["reason"]
