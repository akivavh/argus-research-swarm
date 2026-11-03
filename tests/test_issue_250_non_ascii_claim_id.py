"""Issue #250: a non-ASCII worker claim_id must not block contract emission.

The frozen contract id pattern is ASCII. Namespacing has to transliterate the
worker suffix (NFKD, drop combining marks, then replace anything outside
``[A-Za-z0-9._:-]``) before the subset compiler validates it.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from research_swarm.contracts.compiler import (
    CompilationError,
    compile_shared_contract,
)
from research_swarm.prefixed_ids import safe_id
from research_swarm.publication import publish_controller_result
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_issue_87_contract_compiler import _inject_unbound_claims

_CONTRACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_ACCENTED_WORKER_ID = "53-57-expulsi\u00f3n"
_SPACED_WORKER_ID = "spaced claim"


def test_safe_id_transliterates_non_ascii_worker_claim_suffix() -> None:
    accented = safe_id(
        "claim",
        f"attempt:branch:roster:member:1:claim:{_ACCENTED_WORKER_ID}",
    )
    spaced = safe_id(
        "claim",
        f"attempt:branch:roster:member:1:claim:{_SPACED_WORKER_ID}",
    )
    assert accented == (
        "claim:attempt:branch:roster:member:1:claim:53-57-expulsion"
    )
    assert spaced == (
        "claim:attempt:branch:roster:member:1:claim:spaced-claim"
    )
    assert _CONTRACT_ID.fullmatch(accented)
    assert _CONTRACT_ID.fullmatch(spaced)
    assert safe_id("claim", accented) == accented
    assert safe_id("claim", "claim:claim:X") == "claim:X"
    followup = safe_id(
        "followup",
        "followup:worker-gap:attempt:branch:roster:L07:2:gap:formulaci\u00f3n-manual",
    )
    assert followup == (
        "followup:worker-gap:attempt:branch:roster:L07:2:gap:formulacion-manual"
    )
    assert _CONTRACT_ID.fullmatch(followup)


def test_namespaced_non_ascii_claim_id_compiles_on_subset_path(
    tmp_path: Any,
) -> None:
    quote = "The official policy names the current pipeline architecture."
    sibling = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="issue-250-non-ascii",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.test/issue-250-policy",
                    quote,
                    source_id="official",
                    claim_id=_ACCENTED_WORKER_ID,
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/issue-250-sibling",
                    sibling,
                    source_id="sibling",
                    claim_id=_SPACED_WORKER_ID,
                )
            ],
        },
    )
    assert result.state == "COMPLETED"
    claim_ids = [str(row["claim_id"]) for row in result.claims]
    assert any(item.endswith(":53-57-expulsion") for item in claim_ids)
    assert any(item.endswith(":spaced-claim") for item in claim_ids)
    assert all(_CONTRACT_ID.fullmatch(item) for item in claim_ids)
    assert all(item.isascii() for item in claim_ids)

    _inject_unbound_claims(result, 1)
    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(
            result, artifact_root=tmp_path, verify_artifacts=False
        )
    assert captured.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    published = publish_controller_result(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    contract_emitted = published.contract_document is not None
    assert contract_emitted is True
    assert published.contract_kind == "subset"
    assert published.contract_fallback_error is None
    document = published.contract_document
    assert document is not None
    published_ids = [str(row["claim_id"]) for row in document["claims"]]
    assert any(item.endswith(":53-57-expulsion") for item in published_ids)
    assert any(item.endswith(":spaced-claim") for item in published_ids)
    assert all(_CONTRACT_ID.fullmatch(item) for item in published_ids)
    assert "claim:unbound-book-0" in set(published.omitted["omitted_claims"])
