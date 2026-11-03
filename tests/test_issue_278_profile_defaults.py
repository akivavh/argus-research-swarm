"""New defaults have new identities; sealed methods remain historical evidence."""
from copy import deepcopy

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.builtin_profiles import builtin_qualification_pack, builtin_specialist_candidates
from research_swarm.models import specialist_profile_content_sha256
from research_swarm.profiles import ProfileRegistry
from research_swarm.roster_template import (
    build_template_document, plan_template_start, read_template, render_profile, write_template,
)
from research_swarm.search_plan import member_plan
from tests.test_issue_249_roster_templates import _source_profiles, _source_roster


LEGACY = {
    "evidence-study-design-reviewer": (
        "e81002a0725663b6b976066ae7cbce22e206e0be1c5f44c968519440faf7ff8b",
        "23b0c10f0a2a54937c032c5704551982fa84df34e867f11b2af4542b45a6d037"),
    "evidence-effect-size-analyst": (
        "34e4c2d0d9567bc04e03d0e5a3b5d8a0b30c13582f6d07d8e2a48625559cec3d",
        "4f79ae1854c7bdb90c1dad58baaf2caea64185588c0f49f16b2d87da38604e84"),
}


def test_new_builtin_default_is_x_led_and_has_no_reused_qualification():
    for profile in builtin_specialist_candidates():
        assert profile["version"] == "0.2.0"
        assert profile["required_tools"] == ["XSearch", "WebSearch", "WebFetch"]
        assert profile["qualification"]["qualification_binding"] is None
        assert profile["qualification"]["run_ids"] == []
        assert profile["qualification"]["metrics"] == {}
        pack = builtin_qualification_pack(profile["profile_id"])
        assert pack["version"] == "2"
        assert all("XSearch" in item["objective"] for item in pack["workloads"])


def test_old_builtin_and_pack_hashes_still_resolve_and_register(tmp_path):
    registry = ProfileRegistry(tmp_path)
    for profile in builtin_specialist_candidates(version="0.1.0"):
        expected_profile, expected_pack = LEGACY[profile["profile_id"]]
        assert profile["content_sha256"] == expected_profile
        assert profile["required_tools"] == ["WebSearch", "WebFetch"]
        pack = builtin_qualification_pack(profile["profile_id"], version="1")
        assert sha256_bytes(canonical_json(pack)) == expected_pack
        registry.register(profile)
    for profile in builtin_specialist_candidates():
        registry.register(profile)
    for profile_id, (expected, _) in LEGACY.items():
        assert registry.get(profile_id, "0.1.0").snapshot["content_sha256"] == expected


def test_builtin_plan_variants_have_deterministic_noncolliding_identities(tmp_path):
    registry = ProfileRegistry(tmp_path)
    variants = [builtin_specialist_candidates(search_plan=mode)
                for mode in ("x_first", "web_first", "parallel")]
    assert len({(p["profile_id"], p["version"]) for group in variants for p in group}) == 6
    for group in variants:
        for profile in group:
            registry.register(profile)
            assert profile["content_sha256"] == specialist_profile_content_sha256(profile)
    assert variants[1][0]["required_tools"] == ["WebSearch", "WebFetch"]
    assert variants[2][0]["required_tools"][0] == "XSearch"
    assert builtin_specialist_candidates(search_plan="web_first") == variants[1]
    with pytest.raises(ValueError):
        builtin_specialist_candidates(search_plan="invented")


def template():
    return {"schema_version": "roster-template.v1", "template_id": "plan-template", "version": "1",
            "profile_defaults_version": 2, "default_width": 2, "topology": "PANEL",
            "slots": [{"slot_id": "slot-01", "capability": "DISCOVERY"},
                      {"slot_id": "slot-02", "capability": "SOURCE_TRACE"}],
            "usage_budget": {"max_total_tokens": 100000000},
            "branch_budget": {"max_per_lens": 0, "max_total": 0, "max_waves": 0},
            "context_budget": {"warn_threshold": .25},
            "search_plan": {"default": "x_first", "members": {"slot-02": "web_first"}}}


def expand(document):
    return plan_template_start(document, question="issue 278", topic_slots=None,
                               width=None, usage_budget=None, branch_budget=None,
                               context_budget=None, tool_policy=None)


def test_template_resolves_member_plan_before_defaults_and_keeps_explicit_tools():
    document = template()
    document["content_sha256"] = "a" * 64
    result = expand(document)
    assert [p["required_tools"] for p in result["snapshots"]] == [
        ["XSearch", "WebSearch", "WebFetch"], ["WebSearch", "WebFetch"]]
    assert all(p["version"] == "1.1.0" for p in result["snapshots"])
    document["slots"][0]["required_tools"] = ["WebFetch"]
    document["slots"][1]["required_tools"] = []
    assert [p["required_tools"] for p in expand(document)["snapshots"]] == [["WebFetch"], []]


def test_new_render_defaults_cannot_collide_by_template_and_topic():
    args = {"template_id": "same", "slot": {"slot_id": "slot-01", "capability": "DISCOVERY"},
            "topic": "issue 278"}
    x = render_profile(**args)
    web = render_profile(**args, resolved_plan=member_plan({"search_plan": {"default": "web_first"}}))
    assert x["required_tools"][0] == "XSearch"
    assert web["required_tools"] == ["WebSearch", "WebFetch"]
    assert (x["profile_id"], x["version"]) != (web["profile_id"], web["version"])
    assert render_profile(**args) == x


def test_legacy_template_generator_bytes_and_saved_versions_survive(tmp_path):
    old = render_profile(template_id="old-template", slot={"slot_id": "slot-01", "capability": "DISCOVERY"},
                         topic="issue 278", defaults_version=1)
    assert old["content_sha256"] == "5e2b9ca6fec3fa4f097d260a6e9fa5ee82c9a84d04d29870a2b0654640178894"
    assert old["version"] == "1.0.0"
    document = template()
    document.pop("profile_defaults_version")
    first = write_template(tmp_path, document)
    raw = (tmp_path / "roster-templates" / "plan-template" / "1.json").read_bytes()
    assert all(p["version"] == "1.0.0" for p in expand(first)["snapshots"])
    second = write_template(tmp_path, {**document, "profile_defaults_version": 2})
    assert second["version"] == "2"
    assert read_template(tmp_path, "plan-template", "1") == first
    assert (tmp_path / "roster-templates" / "plan-template" / "1.json").read_bytes() == raw


def test_new_template_marks_its_generator_without_overwriting_source_requirements():
    profiles = _source_profiles()
    before = deepcopy(profiles)
    document = build_template_document(run_id="offline-278", seal_sha256="a" * 64,
        roster=_source_roster(profiles), request={"usage_budget": {"max_total_tokens": 100000000}},
        receipt={"roster_delivery": {"declared": 4, "merged": 4}},
        profiles_by_id={p["profile_id"]: p for p in profiles})
    assert document["profile_defaults_version"] == 2
    assert all(slot["required_tools"] == p["required_tools"] for slot, p in zip(document["slots"], profiles))
    assert profiles == before


def test_new_template_preserves_an_explicit_empty_tool_requirement():
    profiles = _source_profiles()
    profiles[0]["required_tools"] = []
    profiles[0]["content_sha256"] = specialist_profile_content_sha256(profiles[0])
    document = build_template_document(run_id="explicit-none", seal_sha256="a" * 64,
        roster=_source_roster(profiles), request={"usage_budget": {"max_total_tokens": 100000000}},
        receipt={"roster_delivery": {"declared": 4, "merged": 4}},
        profiles_by_id={p["profile_id"]: p for p in profiles})
    assert document["slots"][0]["required_tools"] == []


@pytest.mark.parametrize("mode,prefix", [
    ("parallel", "Your first research turn must call both XSearch and WebSearch"),
    ("x_first", "Your first action must be an XSearch tool call"),
    ("web_first", "Your first action must be a WebSearch tool call"),
])
def test_new_pack_objectives_preserve_the_profile_first_action_contract(mode, prefix):
    for profile in builtin_specialist_candidates(search_plan=mode):
        pack = builtin_qualification_pack(profile["profile_id"])
        for workload in pack["workloads"]:
            assert workload["objective"].startswith(prefix)
            assert profile["method_checklist"][0] in workload["objective"]
            if mode != "web_first":
                assert "empty X result is a valid gap" in workload["objective"]
        assert profile["qualification"]["qualification_binding"] is None
        assert profile["qualification"]["metrics"] == {}
