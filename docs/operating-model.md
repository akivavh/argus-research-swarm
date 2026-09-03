# Operating model

What to choose, in what order, and what the choice means — before the first
`start_research` call. This is not an API reference and not a post-mortem
guide. After a failed or blocked run, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

Every material claim below is checked against the current engine. Where the
code does not settle a question, this page says so.

## Index

The questions an operator has to answer before launching. Each row is a
heading on this page.

| Question | Where |
|---|---|
| In what order do I call the tools? | [Order of operations](#order-of-operations) |
| AUTO, SINGLE, BATCHES, or PANEL — which, and why? | [Two fields, not one](#two-fields-not-one) and [Which topology](#which-topology) |
| What does AUTO actually do? | [AUTO](#auto) |
| Does `chosen_max_concurrency: 1` block a wide panel? | [Concurrency](#concurrency) |
| How wide a roster has actually been run? | [How wide a roster](#how-wide-a-roster) |
| Is there a template for a specialist? | [Authoring template](#authoring-template) |
| `create_profile` or `adapt_profile`? | [Create or adapt](#create-or-adapt) |
| In what state is a profile born, and how does it leave? | [Qualification states](#qualification-states) |
| What artifacts does a promotion produce? | [Promotion artifacts](#promotion-artifacts) |
| Can I use a CANDIDATE for real work? | [Using a CANDIDATE](#using-a-candidate) |
| Are research and qualification the same process? | [Research is not qualification](#research-is-not-qualification) |
| Does a run of good swarms auto-promote a profile? | [Nothing auto-promotes](#nothing-auto-promotes) |
| What is PREFERRED, and when? | [PREFERRED is a second promotion](#preferred-is-a-second-promotion) |
| What happens if I edit a qualified profile? | [A material edit is a new CANDIDATE](#a-material-edit-is-a-new-candidate) |
| When should I qualify a profile? | [When to qualify — not decided](#when-to-qualify--not-decided) |

## Order of operations

MCP and CLI both drive the same catalog and controller. The catalog has an
order; the 22 MCP tools are not a menu.

```text
get_profile_template
  → create_profile                   (lenses written for this request)
  → resolve_roster                   (explicit members + per-run focus → roster.v2)
  → start_research(request, roster, idempotency_key)
  → poll get_research no faster than poll_after_ms
```

Imported catalogs (`list_profiles` / `list_panels`, the agency-agents tree)
are seed material: a starting point to adapt or to compare against, not the
short path. `adapt_profile` / `create_panel` remain available. Resolving by
`panel_id` still requires a per-run `member_focus` for every member
(`ROSTER_FOCUS_REQUIRED` names the member and field if one is missing).

`start_research` takes two JSON documents: `research-request.v1` and the exact
`roster.v2` from `resolve_roster` (sealed `roster.v1` documents still start).
The worker cannot invent the roster. Omitting it fails with `ROSTER_REQUIRED`.
Mutating tools need a fresh `idempotency_key` for the intended operation.

That flow is the MCP server's own `instructions` string
(`research_swarm/mcp_server.py`) and `ROSTER_REQUIRED_GUIDANCE` in
`research_swarm/client_catalog.py`. `capabilities()` advertises
`roster_required_for_start: true`.

**CLI.** `research-swarm start --roster` is required. There is no
`research-swarm resolve-roster` verb. Produce `roster.v2` through MCP, or
assemble JSON that `research_swarm.roster.validate_roster` would accept, and
pass it as an object, `@path`, or `-` on stdin.

**Python.** `ResearchService.start_research` is the same gate. The one exception
is documented under [AUTO](#auto).

While a run is active, the ledger is the research record. When it is terminal,
consume `final/research-record.v1.json` (`research_record` on `get_research`),
not `report.md`. `report.md` is a projection of the same record.
`continue_research` ingests that record as `prior_research_record`.

Hermes, Codex, Cursor, and unnamed MCP hosts: `selecting_client.client_kind`
is one of `CODEX`, `CLAUDE`, `CURSOR`, `CLI`, `OTHER`. A host that is not the
named three uses `OTHER`.

## Two fields, not one

A run carries both a request mode and a roster topology. They are not the same
field, and they are not synonyms.

| Field | Document | Who sets it | What it governs on a normal MCP/CLI start |
|---|---|---|---|
| `mode` | `research-request.v1` | the caller (`--mode`, default `AUTO`) | intake of `lots`; the AUTO collection overlay on workers that have tools |
| `topology` | `roster.v1` | `resolve_roster` (or an explicit roster) | the frozen team: how many members, whether they share a method, whether a synthesis worker runs |

On a `CLIENT_SELECTED` run — every MCP/CLI start today — the controller
materializes the roster before any provider call and sets `route_mode` and
`executed_topology` from **roster topology**, not from request mode
(`ResearchController._new_client_selected_result`). Workers cannot add, remove,
or replace members. `branch_proposals` from a worker are discarded with a
warning.

Set request `mode` to the same value as roster `topology` unless you have a
reason not to. How mismatch is handled:

- `mode: AUTO` with a roster means **unspecified; the roster governs**. The
  run is not rejected and `request_json.mode` is not rewritten. A note
  `mode_resolution: {requested, effective, reason}` is sealed next to the
  request (checkpoint, receipt, `get_research`). Reason:
  `roster topology governs CLIENT_SELECTED runs`.
- An explicit mode other than AUTO that contradicts `roster.topology` is
  rejected in `start_research` **before the run is created**
  (`MODE_TOPOLOGY_MISMATCH`). The message names both values and says that
  with a roster, topology governs. `BATCH` and `BATCHES` are the same
  topology (`capabilities().mode_aliases`).
- `lots` are validated at intake against **request** `mode`
  (`research_swarm.intake` → `normalize_lots`). `PANEL` and `SINGLE` reject
  `lots` there (`LOTS_ONLY_FOR_BATCHES`).
- `start_research` then re-checks `lots` against **roster topology**, but only
  when `local_sources` is non-empty. A BATCHES roster with local files and no
  lots fails with `LOTS_REQUIRED`.
- Request `mode: AUTO` on a worker that is not on the `NONE` tool contract
  injects the AUTO collection overlay (`research_swarm.provider`). That overlay
  is about recall, not about growing the team.

`BATCH` is the legacy wire name for `BATCHES`. `capabilities().mode_aliases`
records that. Prefer `BATCHES` on new requests and rosters.

## Which topology

Choose the **roster topology**. The request mode list in the README (AUTO,
SINGLE, BATCHES, PANEL) is the same vocabulary plus AUTO, which is not a
roster topology (`ROSTER_TOPOLOGIES` in `research_swarm/roster.py`).

| Topology | Use when | Roster shape | What each worker sees |
|---|---|---|---|
| **SINGLE** | One lens, one report | Exactly one member | The whole declared corpus |
| **BATCHES** | One method, material that splits into causal groups you can name (a session plus the subagents it spawned, a PR plus its thread) | At least two members, **one shared** `profile_id` | Only its lot. After every lot finishes, a synthesis worker (`DOMAIN_ADJUDICATION`, tool contract `NONE`) reasons over the combined ledger — it does not concatenate summaries |
| **PANEL** | Same material, different methods that are not substitutes for each other | At least two members, **at least two distinct** `profile_ids`, plus `panel_non_substitutability_reason` | The whole declared corpus, each through its own method |

`resolve_roster` infers topology when you omit it (`infer_roster_topology`):
one member → `SINGLE`; several members sharing one `profile_id` → `BATCHES`;
otherwise → `PANEL`. Prefer setting `topology` explicitly.

A panel template (`panel-template.v1`) is a reusable PANEL roster: at least
two members, topology must be `PANEL`. `list_panels` / `get_panel` /
`create_panel` / `adapt_panel` store those templates. `resolve_roster` can take
`panel_id` + optional `member_ids` **and** `member_focus` (required per
member), or explicit `members` that already carry `focus`.

The sealed finance `finance-library-panel15-legacy-v1` is B1 evidence, not the
living library. `resolve_roster` rejects it (`PANEL_NOT_FOUND`).
`list_profiles` also hides the invented local lanes in
`NOT_LIVING_LIBRARY_PROFILE_IDS`.

**BATCHES lots.** A lot is a declared causal group, not a byte slice. The
worker ceiling is the grok-4.6 input budget of 475 424 tokens (the
`[input_too_large]` figure observed 2026-08-28/29). A lot that does not fit
fails at intake naming that lot (`LOT_EXCEEDS_WORKER_BUDGET`). A lot worker is
`ASSIGNED` when the lot lists `seed_urls` (fetch those URLs, no search) and
`NONE` when `seed_urls` is empty. See the README BATCHES section for the
token-ceiling detail.

BATCHES without `local_sources` and without `lots` is not a path this page
treats as verified. The service-layer `LOTS_REQUIRED` check runs only when
`local_sources` is non-empty. Do not assume a lot-less BATCHES roster
partitions anything: without `lots`, lot workers receive empty assigned
documents and empty assigned URLs (`ResearchController.execute`).

## AUTO

AUTO is three different things. Mixing them is how a preflight turns into an
investigation.

1. **The CLI/request default.** `--mode AUTO` / `research-request.v1` `mode`
   default. On a rostered start this does **not** grow the team. It still
   affects lots intake and the collection overlay, as above.
2. **The collection overlay.** When request mode is AUTO and the worker is not
   on tool contract `NONE`, the provider injects multilingual-recall collection
   instructions. Topology is unchanged.
3. **Controller-owned growth (`LEGACY_DYNAMIC`).** One principal worker;
   validated `branch_proposals` can add branches; `choose_route` stays SINGLE
   until the frontier proves BATCHES or PANEL (`research_swarm/routing.py`).
   PANEL is never inferred from missing `why_non_substitutable`. This path is
   how the README diagram ("visible branches created by the controller")
   works.

(3) is **not** on MCP or CLI. ADR-0027 made every new run `CLIENT_SELECTED` so
a principal Grok session could not invent the team. ADR-0045 reopens exactly
one door: `ResearchService.start_research(..., allow_controller_owned_topology=True)`
with request `mode: AUTO` and **no** roster. The opt-in is a Python keyword,
not a request field, so `research-request.v1` stays byte-compatible. Default
is off. `capabilities().controller_owned_topology_opt_in` advertises it with
`reachable_from: python_api_only`; MCP and CLI do not accept the parameter.

SINGLE, BATCHES, and PANEL cannot use that opt-in: they still need a roster
(`ROSTER_REQUIRED`). Supplying a roster always wins; the flag cannot downgrade
a run to `LEGACY_DYNAMIC`.

On `LEGACY_DYNAMIC` PANEL, the controller may auto-select a
`QUALIFIED`/`PREFERRED` registry match (`ProfileRegistry.select`). CANDIDATE
profiles are not eligible for that selection. Client-selected rosters bind the
pinned snapshot instead, including acknowledged CANDIDATEs
(`_bind_professional_profile`).

## Concurrency

`chosen_max_concurrency` is the archive's **capacity profile**, not the size of
your panel.

`Catalog.capacity_profile()` reads `capacity-profile.v1.json`. Missing or
`status: uncalibrated` yields `chosen_max_concurrency: 1`. A `CALIBRATED`
profile may only record levels **1, 2, 4, 8** in order; `chosen_max_concurrency`
must equal the highest consecutive green level. `ResearchController._capacity`
uses that value as `max_concurrent_workers`, or 1 if uncalibrated.

What it gates:

| Selection | What `chosen_max_concurrency` does |
|---|---|
| `CLIENT_SELECTED` (every MCP/CLI start) | **Nothing to the wave.** Independent roster members share one invoke wave: `wave_width = len(pending_ids)`. Capacity 1/2/4/8 gates adaptive fan-out, not a client-owned panel (`ResearchController.execute`) |
| `LEGACY_DYNAMIC` BATCHES/PANEL | `wave_width = max_concurrent_workers`. BATCHES requested with capacity &lt; 2 is demoted to SINGLE (`CONTROLLED_CAPACITY_GATE_FAILED` if the caller asked for BATCHES explicitly). PANEL with capacity &lt; 2 still runs, serially, and appends a warning |
| `LEGACY_DYNAMIC` SINGLE / AUTO bootstrap | `wave_width = 1` |

A wave of two or more calls `ThreadPoolExecutor(max_workers=len(wave))`. One
member invokes inline.

Calibration is owner/admin CLI: `research-swarm benchmark-capacity`. It is not
an MCP tool. README security model item 6: live-campaign and capacity
calibration stay CLI/admin surfaces.

So `chosen_max_concurrency: 1` does **not** mean "this engine will not run a
wide CLIENT_SELECTED panel." It means adaptive fan-out is uncalibrated. The
panel still schedules every pending member in one wave.

Where that wave shows up, without opening `controller.py`:

- Event journal `runtime/events.v1.jsonl`: a cluster of `attempt_started`
  events whose `payload.started_at` share the same second is one wave. The
  stamps are sequential in a loop before `ThreadPoolExecutor` invoke, so a
  large wave can straddle a second boundary (a 45-member BATCHES wave on
  this archive spanned two consecutive seconds). A later cluster is a later
  wave — retries, or the BATCHES synthesis worker.
- Live `get_research`: `progress.attempt_counts`. During the wave, `RUNNING`
  is the in-flight count; as attempts finish they move to `COMPLETED`,
  `FAILED`, or `AMBIGUOUS`.

### How wide a roster

`validate_roster` has a lower bound (SINGLE = 1, BATCHES/PANEL ≥ 2) and **no
upper bound**. A 15-member PANEL is a valid `roster.v1` if it has 15
heterogeneous `profile_id`s and a non-substitutability reason. Validity is
not evidence that the provider survived the wave.

Verified 2026-09-03 against this machine's sealed archive
(`%LOCALAPPDATA%\ResearchSwarm\runs\*\roster.v1.json`; 145 sealed runs with
a roster):

| Topology | Largest sealed roster | Largest completed with claims |
|---|---|---|
| PANEL | 15 | 11 (10 with a contract) |
| BATCHES | 60 | 45 (with a contract) |

- PANEL 15 (`rs_01M0GF83AMJX9KP65KDAFFBH1N`) blocked at the live-token gate,
  0 claims. 11 (`rs_01M0YNX8NTQC0GXKBZWTR01WEC`,
  `rs_01M0YQ58BKZ8MTGA3B5Q4SDN25`) completed with claims but no contract.
  10 (`rs_01M1E64YJGX6BAYX0Y83KX6FKM`) is the largest with
  `contract_emitted`.
- BATCHES 60 (`rs_01M150M6ZXQARWGQRDYZ200W8X`,
  `rs_01M15XC521P3NPEPQ96QZR466P`) invoked the 60 lot workers, then failed
  `BLOCKED_MODEL_OR_TRACE`. 45 (`rs_01M14ZQ2AC3W6BHNJA40VQCKWF`,
  `rs_01M1C105TQ9A9JZRAYJ6TD97QF`) completed with a contract.

Honest sentence: PANEL 11 verified completed with claims (10 with a
contract); 15 only declared. BATCHES 45 verified completed with a contract;
60 invoked then failed. Wider than that is assumed.

Width also has a **convergence** cost, not only a capacity cost. Same
material, different width, both sealed:

- `rs_01M1GGPXM722WWAXN15KSMWTFH` — 1 lens, 32 claims emitted, synthesis
  kept 32, `contract_emitted` true.
- `rs_01M1GHD893X0ZRY3H31TCC1VAB` — 6 lenses, 192 claims emitted, sealed
  record has no `synthesis` object, `contract_emitted` false.

That is an observation, not a curve. Issue #49 tracks the experiment that
asks at which width an extra lens stops adding. This page does not name
that width; it has not been measured.

## Authoring template

This is the default path. MCP `get_profile_template` returns
`specialist-profile-authoring-template.v1` (`profile_authoring_template` in
`research_swarm/legacy_finance_catalog.py`). Fill it, `create_profile`, then
`resolve_roster` with explicit members and a focus written for this request.

The scaffold is a `specialist-profile-snapshot.v1` with
`qualification_state: CANDIDATE`, empty `qualification_binding`, and
instructions to fill mission, checklist, limits, and `output_schema`. It is a
method scaffold, not a persona and not a claim of professional quality.

Capabilities a profile may declare are the router set: `DISCOVERY`,
`SOURCE_TRACE`, `PRIMARY_DOC_ANALYSIS`, `SCIENTIFIC_METHOD`,
`QUANTITATIVE_ANALYSIS`, `DOMAIN_ADJUDICATION`, `ADVERSARIAL_CHECK`.

`list_profiles` also surfaces the pinned agency-agents catalog under
`catalogs/agency-agents-candidates-v1/`. Those snapshots are CANDIDATE source
bundles. Popularity, an upstream "production-ready" label, or a merge is not
qualification (`research_swarm/agency_agents_catalog.py`). Two clean-room
methods ship in-tree as CANDIDATE:
`evidence-study-design-reviewer` and `evidence-effect-size-analyst`
(`research_swarm/builtin_profiles.py`).

A profile with `regulated_domain: LEGAL` (or a domain that looks legal, or any
legal metadata field) must carry the full legal set: `jurisdiction`,
`legal_as_of`, `source_verified_at`, `requalification_due`,
`authorized_data_classes`, `human_review_required: true`,
`official_source_policy`. `ProfileRegistry.select` skips a LEGAL profile past
`requalification_due`. That is eligibility metadata, not a licence to send
personal or privileged data to a provider.

## Create or adapt

| Tool | When | What it writes |
|---|---|---|
| `create_profile` | New method, new `profile_id` | One immutable CANDIDATE. `qualification_state` other than CANDIDATE → `CANDIDATE_ONLY` |
| `adapt_profile` | Change an existing method | New version (trailing number bumped), **always** CANDIDATE. `qualification` is reset: empty workloads/run_ids, `qualification_binding: null`, `head_to_head_refs: []` |
| `create_panel` / `adapt_panel` | Same pattern for panel templates | CANDIDATE only; adapt bumps version and resets state |

`adapt_profile` refuses adaptations that set `profile_id`, `content_sha256`,
`qualification_state`, `qualification`, or `schema_version`.

CLI equivalents live under `research-swarm profiles` (owner/admin; **not** MCP
tools): `register`, `import-candidate`, `import-candidate-bundle`, `adapt`,
`qualify`, `prefer`, `retire`. `register` and both import verbs also refuse
anything but CANDIDATE. `import-candidate` stores the source bytes and checks
`provenance.upstream_sha256`. `import-candidate-bundle` seals a rebase
directory inventoried by `manifest.v1.json`.

MCP `create_profile` / `adapt_profile` call the same registry `register` path
through `ClientCatalog`. There is nothing on this surface to promote to;
roster.v2 records origin and sharpening, not a certification state. Issue
#48 is closed in reading by the design in #56 (the remaining ladder lives
until part B).

## Qualification states

Four states (`PROFILE_QUALIFICATION_STATES`): `CANDIDATE`, `QUALIFIED`,
`PREFERRED`, `RETIRED`. `list_profiles(states=…)` filters on them.
Every new `roster.v2` member carries `lens_origin` (`authored_for_run`,
`registry`, or `catalog`) and `sharpened` (true when the member `focus` is not
the factory text of the profile or panel). Sealed `roster.v1` members still
carry `qualification_state`; readers accept both.

```text
create / import / adapt
        │
        ▼
   CANDIDATE ──qualify──► QUALIFIED ──prefer──► PREFERRED
        │                      │                     │
        └──────────retire──────┴────────retire───────┘
                              ▼
                           RETIRED
```

A profile is **born CANDIDATE**. There is no generic write of QUALIFIED or
PREFERRED. `ProfileRegistry.register` says so; `ClientCatalog.create_profile`
says so; both import verbs say so.

How it leaves CANDIDATE:

| Transition | From | To | Gate |
|---|---|---|---|
| `qualify` | CANDIDATE | QUALIFIED | Sealed `specialist-profile-promotion-receipt.v1` whose evaluation is `QUALIFICATION` |
| `prefer` | QUALIFIED | PREFERRED | Sealed receipt whose evaluation is `HEAD_TO_HEAD`, with at least one other **QUALIFIED** comparator |
| `adapt` | CANDIDATE, QUALIFIED, or PREFERRED | CANDIDATE (new version) | New immutable version; method may change; qualification does not carry over |
| `retire` | CANDIDATE, QUALIFIED, or PREFERRED | RETIRED (new version) | Method content and qualification metadata must be unchanged |

`qualify` and `prefer` refuse a method-content change: "professional promotion
cannot change the evaluated method; adapt to a new CANDIDATE and qualify that
exact version." Transitions always require a new `version`. Identity
`(profile_id, version)` is immutable on disk.

CLI:

```text
research-swarm profiles qualify <profile_id> <source_version> --snapshot @qualified.json --receipt @receipt.json
research-swarm profiles prefer  <profile_id> <source_version> --snapshot @preferred.json --receipt @receipt.json
research-swarm profiles retire  <profile_id> <source_version> --snapshot @retired.json
```

MCP has none of those verbs. An MCP client can create CANDIDATE profiles
forever and never move one out. See [Nothing auto-promotes](#nothing-auto-promotes)
and issue #48.

### Using a CANDIDATE

Yes. A productive swarm may run entirely on CANDIDATE profiles. New
`roster.v2` documents do not carry `qualification_state` or a candidate
acknowledgement. `resolve_roster` by `panel_id` requires a per-run `focus`
for every member (`ROSTER_FOCUS_REQUIRED`); it no longer fills a canned
acknowledgement. The explicit-`members` path already requires `focus`.

Pin `profile_content_sha256` from `get_profile`; do not invent it. Hash
mismatch is `ROSTER_PROFILE_HASH_MISMATCH`. Sealed `roster.v1` documents
still validate, including their acknowledgement fields.

### Research is not qualification

Starting swarms and promoting a profile are separate processes. A sealed
research run does not write `QUALIFIED`. Ten successful swarms do not write
`QUALIFIED`. The registry only promotes when `qualify` / `prefer` receives a
receipt that binds a sealed evaluation artifact in a local run.

### Nothing auto-promotes

No MCP tool, no `start_research` completion, no `live-campaign` side effect
outside the PROFILE stage, and no "N green runs" counter promotes a profile.
`create_profile` returns `promoted: false`. Agency-agent imports stay
CANDIDATE: "No PROFILE_QUALIFICATION_LIVE receipt. Popularity is not
qualification."

The U3 `live-campaign` CLI (`research-swarm live-campaign … --stage PROFILE`)
is owner/admin, never MCP. Its PROFILE executor currently accepts **only** the
two in-tree clean-room candidates (`PROFILE_CAMPAIGN_CANDIDATE_MISMATCH` if
the campaign names anyone else). On success it writes the evaluation, seals
the run, builds the receipt, and calls `registry.qualify`. That is a
qualification campaign, not a research swarm, and it is not a general
"qualify the profile I just created on MCP" button.

For an arbitrary CANDIDATE, the registry gate is still the same: a sealed
`specialist-profile-evaluation.v1` plus a bound
`specialist-profile-promotion-receipt.v1`, applied with
`research-swarm profiles qualify`. There is no MCP tool that produces those
artifacts. Issue #48 is the decision about whether that restriction is
intended and how a client should learn that a profile is ready to evaluate.

### Promotion artifacts

A successful `qualify` / `prefer` publishes two files under the archive's
`profile-registry/`:

1. `promotion-receipts/profile-<idhash>.json` —
   `specialist-profile-promotion-receipt.v1`
2. `profiles/profile-<idhash>.json` — the new QUALIFIED or PREFERRED snapshot

The receipt has a closed shape: `schema_version`, `transition` (`QUALIFY` or
`PREFER`), `source_profile`, `target_profile`, `evaluation_artifact`,
`receipt_sha256`. `evaluation_artifact` names a **sealed** local run
(`run_id`, `artifact_path`, `artifact_sha256`, `seal_sha256`). An unsealed or
hash-mismatched run is refused.

The evaluation (`specialist-profile-evaluation.v1`) must:

- name the source profile as `winner_profile`
- pass every hard gate: `citation_fidelity`, `critical_claim_support`,
  `social_authority`, `scope_control`, `provenance_license`,
  `trace_model_binding` (all `true`)
- demonstrate a positive `minimum_material_gain` on the declared objective
- bind kernel, tool contract, and benchmark-pack bytes inside that same sealed
  run (`qualification_binding`)
- for QUALIFY: `comparison_profiles` empty (baseline vs treatment of **this**
  method, not another profile)
- for PREFER: at least one distinct comparator whose state is QUALIFIED and
  whose `qualification_binding` matches

`CANDIDATE` snapshots cannot claim a `qualification_binding`. `QUALIFIED` and
`PREFERRED` must have one. `PREFERRED` must also have `head_to_head_refs`.

The live PROFILE campaign writes the evaluation at
`artifacts/profile-evaluation.v1.json` inside its qualification run, then the
receipt. Tests use simulated receipts to prove the gate; they do not prove
professional quality of any profile.

### PREFERRED is a second promotion

`prefer` only accepts `from_states={"QUALIFIED"}`. Head-to-head comparators
must already be QUALIFIED. First promotion is QUALIFY (candidate vs generic
kernel / baseline). PREFERRED is a later comparison between qualified methods
of overlapping scope. The two are not mixed in one receipt.

### A material edit is a new CANDIDATE

`adapt_profile` (MCP) and `profiles adapt` (CLI) always write CANDIDATE and
clear `qualification_binding`. Qualification does not inherit across versions.
To change a QUALIFIED method, adapt, then qualify the new version against a
new sealed evaluation. Retirement cannot silently change the evaluated method.

## When to qualify — not decided

The mechanism above is implemented and fail-closed. **When** to run it is not.

The session that produced this issue recorded a pending operational trigger:
re-use across many swarms, high-stakes decisions, several sealed comparable
runs, competition between profiles, a measurable improvement, a need for
automatic QUALIFIED/PREFERRED selection. None of that is code, configuration,
or a documented owner policy in this repository.

This page will not invent that policy. If someone commissions swarm after
swarm and never says "qualify", the engine keeps using the profiles as
pinned. The usage ledger that would answer "is there enough evidence about
this lens" is part C of #56, not this page.

## After start

`capabilities().poll_after_ms` is 2000. Poll `get_research` no faster than
that. Closing the MCP stdio process does not stop a run.

Terminal states include COMPLETED, FAILED, BLOCKED, CANCELLED. FAILED and
BLOCKED usually keep the ledger; see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#reprocessing-a-failed-run).

Canonical product: `final/research-record.v1.json`. Also present:
`final/claims.json`, `final/sources.json`, `final/gaps.json`,
`final/run-receipt.v1.json`. `verify_run` checks the seal; it is not a
substitute for reading claims and sources.

## What this page does not settle

| Topic | Status |
|---|---|
| Live provider capacity for a roster wider than 2 | Unverified. Issue #49 |
| When qualification is worth running | Owner policy, not documented. Issue #48 |
| MCP path to QUALIFIED | None today. Issue #48 |
| Turnkey qualification campaign for an arbitrary MCP-created profile | Not productized. The registry gate is general; the U3 PROFILE executor is not |
| Controller-owned AUTO from MCP or CLI | Not exposed. Python keyword only |

Checked against: `research_swarm/mcp_server.py`, `client_catalog.py`,
`roster.py`, `service.py`, `controller.py`, `routing.py`, `profiles.py`,
`profile_evaluation.py`, `builtin_profiles.py`, `agency_agents_catalog.py`,
`catalog.py` (capacity profile), `cli.py`, `intake.py`, `lots.py`,
`live_execution.py` (PROFILE stage), `models.py` (snapshot and states).
)
