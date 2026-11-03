"""Independent request-contract oracles for policy narrowing and branch budgets."""

from __future__ import annotations

from copy import deepcopy

from hypothesis import example, given, settings, strategies as st
import pytest

from research_swarm.intake import effective_branch_budget, normalize_branch_budget
from research_swarm.models import IntakeError
from research_swarm.tool_policy import normalize_tool_policy, resolve_allowed_native_tools


# These are the public request contract's names and defaults, not values
# obtained from the implementation under test.
TOOLS = ("WebSearch", "WebFetch", "XSearch")
AXES = ("max_per_lens", "max_total", "max_waves")
ZERO_BUDGET = {"max_per_lens": 0, "max_total": 0, "max_waves": 0}
CONTRACT_TOOLS = {
    "WEB": TOOLS,
    "NONE": (),
    "ASSIGNED": ("WebFetch",),
}
REPRODUCIBLE = settings(derandomize=True, database=None)

tool_lists = st.lists(st.sampled_from(TOOLS), unique=True)
layers = st.fixed_dictionaries(
    {}, optional={"allow": tool_lists, "deny": tool_lists},
).filter(bool)
policies = st.fixed_dictionaries(
    {},
    optional={
        "allow": tool_lists,
        "deny": tool_lists,
        "members": st.dictionaries(st.sampled_from(("first", "second")), layers),
    },
).filter(bool)
budgets = st.fixed_dictionaries(
    {}, optional={axis: st.one_of(st.none(), st.integers(min_value=0)) for axis in AXES},
)


@REPRODUCIBLE
@given(policy=policies)
@example(policy={"members": {"first": {"allow": ["WebFetch"]}}})
def test_valid_policy_keeps_its_declared_layers_without_mutation(policy: dict) -> None:
    expected = deepcopy(policy)

    assert normalize_tool_policy(policy) == expected
    assert policy == expected


@REPRODUCIBLE
@given(tool=st.sampled_from(TOOLS))
def test_policy_normalizes_tool_names_and_member_ids(tool: str) -> None:
    assert normalize_tool_policy({
        "allow": [f" {tool} "],
        "members": {" first ": {"deny": [f"\t{tool}\n"]}},
    }) == {"allow": [tool], "members": {"first": {"deny": [tool]}}}


bad_tool_lists = st.one_of(
    st.booleans(), st.integers(), st.text(), st.dictionaries(st.text(), st.integers()),
    st.lists(st.sampled_from(("Bash", "Read", "websearch", "", " ")), min_size=1),
    st.sampled_from(TOOLS).map(lambda tool: [tool, tool]),
)


@REPRODUCIBLE
@given(field=st.sampled_from(("allow", "deny")), value=bad_tool_lists, member=st.booleans())
def test_malformed_tool_lists_are_rejected_in_either_layer(field, value, member) -> None:
    policy = (
        {"deny": [], "members": {"first": {field: value}}}
        if member else {field: value}
    )
    with pytest.raises(IntakeError):
        normalize_tool_policy(policy)


@pytest.mark.parametrize("member_id", ["", " ", "\t", 0, None])
def test_member_ids_must_be_nonempty_strings(member_id) -> None:
    with pytest.raises(IntakeError):
        normalize_tool_policy({"deny": [], "members": {member_id: {"deny": []}}})


@REPRODUCIBLE
@given(child=st.one_of(
    st.none(), st.booleans(), st.integers(), st.text(), st.lists(st.integers()),
    st.just({}), st.just({"unexpected": []}),
))
def test_member_layers_require_a_declared_allow_or_deny(child) -> None:
    with pytest.raises(IntakeError):
        normalize_tool_policy({"deny": [], "members": {"first": child}})


@pytest.mark.parametrize("members", [[], "first", True, 1])
def test_members_must_be_an_object(members) -> None:
    with pytest.raises(IntakeError):
        normalize_tool_policy({"deny": [], "members": members})


@REPRODUCIBLE
@given(
    contract=st.sampled_from(tuple(CONTRACT_TOOLS)),
    policy=policies,
    member_id=st.sampled_from((None, "first", "second", "absent")),
)
@example(contract="WEB", policy={"members": {"first": {"allow": ["WebFetch"]}}}, member_id="first")
@example(contract="WEB", policy={"members": {"first": {"deny": ["XSearch"]}}}, member_id="first")
@example(contract="ASSIGNED", policy={"deny": ["WebFetch"], "members": {"first": {"allow": ["WebFetch"]}}}, member_id="first")
@example(contract="WEB", policy={"allow": ["XSearch"], "members": {"first": {"allow": ["WebFetch"]}}}, member_id="first")
def test_effective_permissions_follow_the_per_tool_contract(contract, policy, member_id) -> None:
    before = deepcopy(policy)
    overlay = policy.get("members", {}).get(member_id, {})
    # A tool is usable only when every applicable layer permits it. A member
    # allow cannot restore anything removed by the contract or the run policy.
    expected = frozenset(
        tool for tool in CONTRACT_TOOLS[contract]
        if ("allow" not in policy or tool in policy["allow"])
        and tool not in policy.get("deny", [])
        and ("allow" not in overlay or tool in overlay["allow"])
        and tool not in overlay.get("deny", [])
    )

    assert resolve_allowed_native_tools(
        tool_contract=contract, policy=policy, member_id=member_id,
    ) == expected
    assert resolve_allowed_native_tools(contract, policy, member_id=member_id) == expected
    assert policy == before


@pytest.mark.parametrize("contract", tuple(CONTRACT_TOOLS))
def test_omitted_policy_retains_the_distinct_no_policy_result(contract: str) -> None:
    assert normalize_tool_policy(None) is None
    assert resolve_allowed_native_tools(contract, None) is None


@REPRODUCIBLE
@given(raw=budgets)
@example(raw={})
@example(raw={"max_per_lens": 0, "max_total": None})
def test_partial_budgets_preserve_values_and_default_only_missing_axes(raw: dict) -> None:
    before = deepcopy(raw)
    expected = {axis: raw[axis] if axis in raw else 0 for axis in AXES}

    assert normalize_branch_budget(raw) == expected
    assert effective_branch_budget(raw) == expected
    assert raw == before


bad_axis_values = st.one_of(
    st.booleans(), st.integers(max_value=-1), st.text(), st.lists(st.integers()),
    st.sampled_from((-1.5, 0.5, 1.5)),
)


@REPRODUCIBLE
@given(axis=st.sampled_from(AXES), value=bad_axis_values)
@example(axis="max_total", value=True)
@example(axis="max_per_lens", value=False)
def test_invalid_axes_are_rejected_and_effective_budget_fails_closed(axis, value) -> None:
    raw = {axis: value}
    with pytest.raises(IntakeError):
        normalize_branch_budget(raw)
    assert effective_branch_budget(raw) == ZERO_BUDGET


@REPRODUCIBLE
@given(raw=st.one_of(st.none(), st.booleans(), st.integers(), st.text(), st.lists(st.integers())))
@example(raw=None)
def test_omitted_or_malformed_whole_budgets_have_zero_effective_caps(raw) -> None:
    if raw is None:
        assert normalize_branch_budget(raw) is None
    else:
        with pytest.raises(IntakeError):
            normalize_branch_budget(raw)
    assert effective_branch_budget(raw) == ZERO_BUDGET


@REPRODUCIBLE
@given(value=st.one_of(st.none(), st.integers()))
def test_unknown_budget_fields_are_rejected_instead_of_ignored(value) -> None:
    with pytest.raises(IntakeError):
        normalize_branch_budget({"unexpected": value})
    assert effective_branch_budget({"unexpected": value}) == ZERO_BUDGET
