"""Upgrade replay must preserve the old mutation identity and archived bytes."""
import json

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.catalog import IdempotencyConflict
from research_swarm.intake import validate_research_request
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_issue_278_search_plan import payload


def legacy_fixture(service, raw, roster, schema_version="research-request.v1.1", provider_configuration=None):
    # Synthetic pre-v1.3 archive, before sealing; production archives are never edited.
    record = service.catalog.start_run({**raw, "search_plan": {"default": "web_first"}},
                                      "owner", "client", "legacy-key", roster=roster,
                                      provider_configuration=provider_configuration)
    old = validate_research_request(raw).to_dict()
    old.pop("search_plan", None)
    old["schema_version"] = schema_version
    mutation_payload = {"request": old, "continuation_of": None,
                        "roster_sha256": roster["roster_sha256"]}
    if provider_configuration is not None:
        mutation_payload["provider_configuration"] = provider_configuration
    digest = sha256_bytes(canonical_json(mutation_payload))
    service.catalog.archive(record.run_id).write_atomic("request.v1.json", old)
    service.catalog.archive(record.run_id).path.joinpath("runtime/search-plan.v1.json").unlink(missing_ok=True)
    with service.catalog._transaction() as connection:
        connection.execute("UPDATE runs SET request_json=? WHERE run_id=?", (json.dumps(old), record.run_id))
        connection.execute("UPDATE mutations SET payload_hash=? WHERE owner_id=? AND operation=? AND idempotency_key=?",
                           (digest, "owner", "start_research", "legacy-key"))
    return record.run_id


def test_original_pre_upgrade_start_key_returns_same_run_and_old_bytes(tmp_path):
    launched = []
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=launched.append)
    roster = minimal_qualified_roster()
    raw = payload(tool_policy={"deny": ["XSearch"]})
    run_id = legacy_fixture(service, raw, roster)
    path = service.catalog.archive(run_id).path / "request.v1.json"
    before = path.read_bytes()
    replay = service.start_research(raw, idempotency_key="legacy-key", roster=roster)
    assert replay["run_id"] == run_id
    assert path.read_bytes() == before
    assert "search_plan" not in service.catalog.get_run(run_id).request
    assert not launched


def test_same_legacy_key_with_changed_explicit_plan_conflicts(tmp_path):
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    roster = minimal_qualified_roster()
    raw = payload()
    legacy_fixture(service, raw, roster)
    with pytest.raises(Exception) as error:
        service.start_research({**raw, "search_plan": {"default": "web_first"}},
                               idempotency_key="legacy-key", roster=roster)
    assert getattr(error.value, "code", "") == "IDEMPOTENCY_CONFLICT" or isinstance(error.value, IdempotencyConflict)


def test_continuation_inherits_complete_parent_plan_before_new_default(tmp_path):
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    roster = minimal_qualified_roster()
    member = roster["members"][0]["member_id"]
    plan = {"default": "web_first", "members": {member: "parallel"}}
    parent = service.start_research(payload(search_plan=plan), roster=roster, idempotency_key="parent")
    child = service.continue_research(parent["run_id"], payload(), idempotency_key="child")
    assert service.catalog.get_run(child["run_id"]).request["search_plan"] == plan
    replaced = service.continue_research(parent["run_id"], payload(search_plan={"default": "web_first"}),
                                        idempotency_key="replace-child")
    assert service.catalog.get_run(replaced["run_id"]).request["search_plan"] == {"default": "web_first", "members": {}}


def test_supervising_old_queued_request_does_not_upgrade_its_intent(tmp_path):
    from research_swarm.provider import ScriptedProvider
    from tests.test_checkpoint_recovery import _empty_output
    provider = ScriptedProvider([_empty_output()])
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run_id = legacy_fixture(service, payload(tool_policy={"deny": ["XSearch"]}), minimal_qualified_roster())
    service.supervise(run_id)
    assert len(provider.invocations) == 1
    assert "search_plan" not in provider.invocations[0].request
    assert "search_plan" not in service.catalog.get_run(run_id).request


def test_current_start_idempotency_defaults_once_and_conflicts_on_changed_plan(tmp_path):
    from research_swarm.service import ServiceError
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    roster = minimal_qualified_roster()
    first = service.start_research(payload(), roster=roster, idempotency_key="current-key")
    replay = service.start_research(payload(), roster=roster, idempotency_key="current-key")
    assert replay["run_id"] == first["run_id"]
    with pytest.raises(ServiceError) as error:
        service.start_research(payload(search_plan={"default": "web_first"}),
            roster=roster, idempotency_key="current-key")
    assert error.value.code == "IDEMPOTENCY_CONFLICT"


def test_original_legacy_template_key_replays_before_new_plan_expansion(tmp_path):
    from research_swarm.roster_template import build_template_document, write_template
    from tests.test_issue_249_roster_templates import _source_profiles, _source_roster
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    profiles = _source_profiles()
    document = build_template_document(run_id="old-template-source", seal_sha256="a" * 64,
        roster=_source_roster(profiles), request={"usage_budget": {"max_total_tokens": 100000000}},
        receipt={"roster_delivery": {"declared": 4, "merged": 4}},
        profiles_by_id={p["profile_id"]: p for p in profiles})
    assert "search_plan" not in document
    saved = write_template(tmp_path, document)
    raw = payload()
    expanded = service.expand_template(saved["template_id"], request=raw)
    original_expanded = {key: value for key, value in expanded["request"].items() if key != "search_plan"}
    original_expanded["schema_version"] = "research-request.v1.2"
    run_id = legacy_fixture(service, original_expanded, expanded["roster"], schema_version="research-request.v1.2")
    before = service.catalog.archive(run_id).path.joinpath("request.v1.json").read_bytes()
    replay = service.start_research(raw, template=saved["template_id"], idempotency_key="legacy-key")
    assert replay["run_id"] == run_id
    assert service.catalog.archive(run_id).path.joinpath("request.v1.json").read_bytes() == before
    from research_swarm.service import ServiceError
    with pytest.raises(ServiceError) as error:
        service.start_research({**raw, "search_plan": {"default": "x_first"}},
            template=saved["template_id"], idempotency_key="legacy-key")
    assert error.value.code == "IDEMPOTENCY_CONFLICT"
    assert service.catalog.archive(run_id).path.joinpath("request.v1.json").read_bytes() == before
