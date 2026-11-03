# Team preset template

Fill `team-preset.template.json`, pin `content_sha256` with
`research_swarm.team_presets.preset_content_sha256`, store it under
`catalogs/team-presets/<preset_id>/preset.json`, and ship the member
profiles next to it under `profiles/`. `create_preset` on the client catalog
writes an immutable registry version. Comments cannot live in the JSON.

A preset is not a panel template. `panel-template.v1` still needs per-run
`member_focus` and a hand-written request. A preset expands at intake to an
exact `roster.v2` and a full request.

## Required fields

- `preset_id`, `version`, `content_sha256` (hash of the unsigned object)
- `topology`: `PANEL` (`TEAM` is not accepted until that topology lands)
- `members`: at least two. Each row pins `profile_id` / `profile_version` /
  `profile_content_sha256` and carries default `mission`, `focus` and
  `starter_queries`. A general preset uses `{question}` and `{owner:key}`
  in `starter_queries`. Intake replaces those tokens and drops a query whose
  owner key was not supplied. An example query from another topic stays out
  of `starter_queries`, because that field is the roster seed.
- `non_substitutability_reason`
- `request_skeleton.deliverable`, `constraints`, `usage_budget.max_total_tokens`
- `owner_inputs`: ordered `{key, prompt, required, per_case_instruction}`
- `language`: language of the brief

## How it is used

```
research-swarm start --preset <preset_id> --question "..." \
  --owner-input key=value --idempotency-key <fresh-key>
```

MCP: `start_research(request, idempotency_key, preset=..., owner_inputs=...)`.

Missing required owner inputs without `--per-case` park the run in
`WAITING_FOR_INPUT` (`OWNER_INPUT`) before any provider call. `--per-case`
dispatches and turns each missing key into a constraint.

The sealed request records `preset.preset_id`, `preset.version` and
`preset.content_sha256`. Changing the preset file later cannot alter a past
run.

Shipped example: `everyday-decision`. A narrower preset (one or two lenses,
for example a card-price check) is the same object with fewer members.
