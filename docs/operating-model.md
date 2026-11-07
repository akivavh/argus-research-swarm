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
| Can I skip authoring four profiles? | [Team presets](#team-presets) |
| What goes in the request? | [Request template](#request-template) |
| How much of a weekly pool does a width cost? | [Sizing a run](#sizing-a-run) |
| AUTO, SINGLE, BATCHES, PANEL, or TEAM — which, and why? | [Two fields, not one](#two-fields-not-one) and [Which topology](#which-topology) |
| What does AUTO actually do? | [AUTO](#auto) |
| Does `chosen_max_concurrency: 1` block a wide panel? | [Concurrency](#concurrency) |
| How wide a roster has actually been run? | [How wide a roster](#how-wide-a-roster) |
| Is there a template for a specialist? | [Authoring template](#authoring-template) |
| `create_profile` or `adapt_profile`? | [Create or adapt](#create-or-adapt) |
| How does the catalog work without certification states? | [Catalog without states](#catalog-without-states) |
| What does the usage ledger measure? | [Usage ledger](#usage-ledger) |
| How do I restrict WebSearch / WebFetch / XSearch for a run? | [Tool policy](#tool-policy) |
| How do lens-proposed branches run without CLI sub-agents? | [Branch budget](#branch-budget) |
| How does optional adversarial verification work? | [Adversarial verification](#adversarial-verification) |
| What did this campaign actually use? | [Capability usage](#capability-usage) |
| How does a campaign close? | [Campaign closing](#campaign-closing) |
| Where does the swarm ask about itself? | [Self-question arm](#self-question-arm) |
| How do git worktrees interact with the editable install? | [Worktrees and the editable install](#worktrees-and-the-editable-install) |
| How does this relate to Grok Build workflows? | [Grok Build workflows](#how-this-relates-to-grok-build-workflows) |
| How does the self-improvement loop measure a change? | [Self-improvement loop](#self-improvement-loop) |

## How this relates to Grok Build workflows

Grok Build's `/deep-research` runs Plan, Research, Verify, then Report inside
the product. Argus does not replace that output. It adds retained source
bytes, a ledger, sealed receipts, presets, and an MCP run lifecycle
(`start_research`, `get_research`, `verify_run`). A worker that runs inside
a native Grok Build workflow is under evaluation
([issue #173](https://github.com/akivavh/argus-research-swarm/issues/173)).

## Order of operations

MCP and CLI both drive the same catalog and controller. The default path is
one call: `start_research(request, idempotency_key, preset=…)`. `list_presets`
returns a one-line `use_when` for each preset so a client can choose without
reading the roster. A missing required owner input parks the run at
`WAITING_FOR_INPUT` before any provider call; `provide_research_input` then
`resume_research` continue it. `verify_run` checks the seal.

The MCP `instructions` string (`research_swarm/mcp_server.py`) names that path
and `--advanced`. `ROSTER_REQUIRED_GUIDANCE` in
`research_swarm/client_catalog.py` is the error when a start has neither a
preset nor a roster. `capabilities()` advertises `roster_required_for_start:
true` and `mcp_advanced_flag`: `--advanced`.

Roster authoring is `research-swarm mcp --advanced`. That layer adds profiles,
panels, `resolve_roster`, artifacts, `search_evidence`, and `list_runs`. The
default server does not expose them.

```text
get_profile_template
  → create_profile                   (lenses written for this request)
  → resolve_roster                   (explicit members + per-run focus → roster.v2)
  → start_research(request, roster, idempotency_key)
  → poll get_research no faster than poll_after_ms
```

Imported catalogs (`list_profiles` / `list_panels`, the agency-agents tree)
are seed material: a starting point to adapt or to compare against, not the
short path. `adapt_profile` / `create_panel` remain available.

`resolve_roster` builds a CLIENT_SELECTED `roster.v2`.
`selecting_client.client_kind` is `CODEX`, `CLAUDE`, `CURSOR`, `CLI`, or
`OTHER`. An explicit member carries `member_id`, `profile_id`,
`profile_version`, `profile_content_sha256` (the profile's `content_sha256`
from `get_profile`), `mission`, `focus`, and `starter_queries`. A pin that
does not match is `ROSTER_PROFILE_HASH_MISMATCH`; an unknown profile is
`ROSTER_PROFILE_LOOKUP_FAILED`. The server derives `lens_origin` and
`sharpened`; do not send them. A `panel_id` resolve still needs `member_focus`
for every member (`ROSTER_FOCUS_REQUIRED` names the member and field). Each
sealed member carries `usage_at_selection`. A lens with zero participations
stays selectable. `topology`, when set, is `SINGLE`, `BATCH`, `BATCHES`, or
`PANEL`.

`start_research` accepts `research-request.v1` or v1.1 fields, including
`usage_budget` and `campaign`. An omitted budget applies the 50M default.
`preset` expands to `roster.v2` and a full request at intake; pass owner
answers in `owner_inputs`. `per_case` turns missing required owner inputs into
per-case constraints instead of parking. Sealed `roster.v1` documents still
start. The worker cannot invent the roster. Omitting both preset and roster
fails with `ROSTER_REQUIRED`. `allow_controller_owned_topology` is not a
parameter of the MCP tool. Owner descriptions belong in `request.owner_context`,
one entry per line, tagged `owner_stated`, `inferred_by_client`, or
`derived_from_session` with `source_ref`. Local audit paths go in
`request.local_sources`; workers never receive filesystem paths. Mutating tools
need a fresh `idempotency_key` for the intended operation. Poll `get_research`
no faster than `poll_after_ms`. While a run is active the ledger is the
record; when it is terminal, consume `final/research-record.v1.json`, not
`report.md`. `continue_research` ingests that record as
`prior_research_record`. A continuation that omits `usage_budget` inherits
the parent run's explicit `max_total_tokens` in full: the sealed budget is
per run, so tokens the parent already spent are not subtracted, and the
sealed `ceiling_source` stays `explicit`. CLI `continue --max-total-tokens`
(or a `usage_budget` on the request) sets another ceiling. The continue
response field `usage_ceiling.warning` is set when that choice drops the
parent's explicit ceiling, or when an explicit parent ceiling cannot be
read. A parent whose ceiling is the documented default leaves the
continuation on that default. Social content is a discovery signal, not final
authority. `BATCH` is the legacy wire name for `BATCHES`.

**CLI.** `research-swarm start --roster` is required unless `--preset` expands
one. There is no `research-swarm resolve-roster` verb. Produce `roster.v2`
with `research-swarm mcp --advanced`, or assemble JSON that
`research_swarm.roster.validate_roster` would accept, and pass it as an object,
`@path`, or `-` on stdin. `--preset` is the short path for a shipped preset.

## Team presets

A preset is a frozen roster plus a request skeleton for one topology
(currently PANEL), and "team" in `team-preset.v1` is unrelated to the TEAM
topology of [issue #60](https://github.com/akivavh/argus-research-swarm/issues/60).

A `team-preset.v1` catalog object bundles roster members, a request skeleton,
owner-input questions, a default `usage_budget`, and the output language.
It is a sibling of `panel-template.v1`: versioned, pinned by `content_sha256`,
never host-executed instructions. `panel-template.v1` still needs per-run
`member_focus` and a hand-written request; a preset does not.

`capabilities().team_presets.ids` lists what is loaded, and
`capabilities().team_presets.use_when` is one line per id (the same line
`list_presets` puts on each row). CLI `presets list|show`
and MCP `list_presets` / `get_preset` read the same catalog. Shipped profiles
under `catalogs/team-presets/` register into the live profile registry on first
use.

**One call.** `research-swarm start --preset everyday-decision --question "..."`
or MCP `start_research(..., preset="everyday-decision")`. Intake expands the
preset to an exact `roster.v2` and a full request. The sealed `request.v1.json`
carries `preset.preset_id`, `preset.version` and `preset.content_sha256`, so a
later preset edit cannot alter a past run. `research-swarm estimate --preset`
expands first; no roster file is required.

**Questionnaire pause.** `owner_inputs` marked `required` that are absent from
`--owner-input` / `owner_inputs` / `owner_context`, and without `--per-case`,
create the run in `WAITING_FOR_INPUT` with one `pending_input_requests` row
per missing field (`InputRequestKind.OWNER_INPUT`) **before any provider
call**. Answer with `provide_research_input`, then `resume_research`. With
`--per-case` the run dispatches immediately and each missing field becomes a
constraint to answer per case and list as a gap.

**Brief.** A COMPLETED preset run writes `final/brief.md` in the preset
language: the decision, the deliverable table with sourced figures, the
cheaper option, what to check before buying, sources with dates, and an
explicit not-verified list. The header states it is a derivation of the
sealed contract. `followup_required` rows render as checks before deciding,
not as failure. `report.md` and the contract are unchanged. The receipt
counts `capability_usage.search_result_urls_seen`. A follow-up turn is
first-class: `continue_research` with the prior record.

**Partial roster.** Preset members are non-substitutable. If a lens exhausts
the empty-lens retry cap of 5, the run parks `WAITING_FOR_INPUT` with kind
`PARTIAL_ROSTER` (`accept_partial` or `retry_member`). Runs without a preset
continue and seal `COMPLETED` with `roster_delivery` and a
`ROSTER PARTIALLY DELIVERED` banner on `report.md` / `brief.md`. There is no
`COMPLETED_WITH_ISSUES` terminal state; `get_research` exposes
`roster_delivery` so a client does not parse `failed_branches`.

Shipped: `everyday-decision` (four lenses: `PRIMARY_DOC_ANALYSIS`,
`QUANTITATIVE_ANALYSIS` market, `QUANTITATIVE_ANALYSIS` cost/alternatives,
`ADVERSARIAL_CHECK`; default ceiling 10 M tokens). Also
`source-first-question`, `capability-audit`, and `option-comparison`
(three lenses each, default ceiling 6 M tokens). Their `starter_queries` are
`{question}` and `{owner:key}` placeholders. Intake replaces them from the
question and the supplied owner inputs, and drops a query whose owner key was
not supplied, so an example from another topic is not a roster seed. Also `contract-dispute`
(four lenses: statutes and regulator pages, the provider's own terms,
dated user outcomes, and an adversarial verifier; owner inputs
`jurisdiction`, `provider`, `contract_dates`, `promised_vs_written`,
`as_of`; default ceiling 6 M tokens). Its starter queries do not ask for
shop listings. The preset tells the owner to redact names, contract
numbers, and addresses; the lenses do not need them. The verifier must
open the provider's primary document, including the withdrawal notice,
before accepting a third-party claim about that provider. `XSearch` is on the
community or user-report lens of those presets, not on every lens.
Authoring template: [`templates/team-preset.template.json`](../templates/team-preset.template.json).

**Python.** `ResearchService.start_research` is the same gate. The one exception
is documented under [AUTO](#auto).

While a run is active, the ledger is the research record. When it is terminal,
consume `final/research-record.v1.json` (`research_record` on `get_research`),
not `report.md`. `report.md` is a projection of the same record.
`continue_research` ingests that record as `prior_research_record`.

Hermes, Codex, Cursor, and unnamed MCP hosts: `selecting_client.client_kind`
is one of `CODEX`, `CLAUDE`, `CURSOR`, `CLI`, `OTHER`. A host that is not the
named three uses `OTHER`.

## Request template

A request is four parts, in this order. The fillable JSON is
[`templates/research-request.template.json`](../templates/research-request.template.json);
comments live in the sibling
[`templates/research-request.template.md`](../templates/research-request.template.md)
because intake JSON cannot carry them. The JSON is valid intake as written.

1. **The result needed.** `question` is a decision or a deliverable with
   acceptance criteria, not a topic. `deliverable` says what would make that
   result sufficient.
2. **Context the lenses cannot find.** Attach only what is own and central —
   proprietary documents, decisions, current state that the lenses cannot
   find outside. Each `local_sources` path needs its size and a one-line
   justification (the sibling markdown). Public URLs and research already
   on the web are `seed_urls`, discovered not attached. Campaign G arm K
   (width 4, n=2) measured the split: two owner law documents retained
   **+70 %** claims versus no attachments; stacking three public reports on
   top of those laws was **+14 %** versus no attachments (below "laws
   only") and one lens hit 505k input tokens. Runs
   `rs_01M1PK5914F6X9A8RPPP24R5CP`, `rs_01M1PK59Y9QQ12Y0S6N2ZBPK4Y`,
   `rs_01M1PK5AW515M5ECWQCNPVD96F`, `rs_01M1PK5BZZTH46A3FCP2F00SXG`,
   `rs_01M1PK5D5A2ZH665GSF913JM5C`, `rs_01M1PK5EGAMATG6TGCH8JWKPNH`.
3. **Search shape**, from measured data: width 4–8 for a bounded question, 32
   for a survey; depth rounds when follow-ups are expected; `tool_policy` /
   X-first `focus` when the answer lives in recent discourse; `branch_budget`
   when lenses should open new lines (omit that field until intake accepts it).
4. **How to read the result.** Retained claims, single-origin sources, omitted
   items and reasons, `capability_usage`, and `context_budget` on the sealed
   receipt decide whether the run paid. `report.md` does not.

`research-swarm start` and MCP `start_research` (the create path) print
`context_budget`: estimated tokens of attached material (`canonical_bytes/3`
after host projection) as a share of the per-lens input budget (475,424).
Optional request field `context_budget: {"warn_threshold": 0.25}` (0–1;
default 0.25 if omitted) is sealed on `request.v1.json`. Start and the receipt
both read that stored value, so they cannot disagree. The CLI env
`RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD` is only a default when
constructing a request from flags; a value outside 0–1 is
`INVALID_RESEARCH_REQUEST` and no run is created. At or above the sealed
threshold the JSON includes `warning` suggesting a split by lens (`focus`) or
a trim. It does not refuse. The 25 % warning is the brake, not the goal:
attach only the own, central files and stay well below the threshold; do
not fill the share with public material. Seed pages actually fetched are
already in tool usage; they are not added to that estimate. The same block
is sealed on `final/run-receipt.v1.json` next to `capability_usage`, with
lens input-token min / median / max from `provider/attempt-*/stdout*.json`
and `retained_claims`.

Width, token ceilings and `research-swarm estimate` are in README
[Sizing a run](../README.md#sizing-a-run) and in [Sizing a run](#sizing-a-run)
below. `usage_budget` omitted applies the documented 50 M default; 128
members still need an explicit 200 M field.

## Sizing a run

The request-template width hints above are not a cost table. The numbers here
are regenerated 2026-09-10 from sealed COMPLETED PANEL archives (catalog-
recorded digest, CLI `stdout.json` usage, cache reads included). The weekly
pool default is 1.05 billion CLI-reported tokens — an equivalent, not a
contract. No currency figures. Refresh:

```
python scripts/usage_table_from_sealed_runs.py --manifest scripts/data/issue138_usage_ids.json --runs-dir %LOCALAPPDATA%/ResearchSwarm/runs --historical
```

The script refuses unsigned receipts, binds `--recorded-seal` (or the
catalog fallback `result.seal.seal_sha256`), and hashes only the files it
reads. Partial usage is listed as incomplete and is not treated as exact.

| PANEL members | runs | tokens per run, median | max | share of one weekly pool (median) |
|---|---|---|---|---|
| 4 | 46 | 4.4 M | 10.8 M | 0.4 % |
| 8 | 3 | 11.5 M | 11.8 M | 1.1 % |
| 16 | 3 | 21.2 M | 30.0 M | 2.0 % |
| 32 | 2 | 39.7 M | 40.5 M | 3.8 % |
| 64 | 2 | 85.7 M | 89.7 M | 8.2 % |
| 128 | 2 | 165.6 M | 189.1 M | 15.8 % |

Per lens (stdout attempt/session, n=947): min ~0, median 1.0 M, p75 1.4 M,
max 3.2 M. Cache reads are 76 % of this volume. Historical 2026-09-07: per-lens
median 0.99 M, p75 1.42 M, max 3.86 M; new (non-cached) median 0.24 M;
BATCHES lots 0.20 M per worker; cache reads 69 %.

Same question (#49 design-laws audit). Exclusive web sources are post-dedup
sealed nodes (`measure_sources_and_claims`). Retained claims are
`synthesis.claims` on the original seal.

| members | tokens per run | share of a weekly pool | retained claims | exclusive web sources | claims per M tokens | new sources per M tokens |
|---|---|---|---|---|---|---|
| 16 | 21.2 M | 2.0 % | 470 | 107 | 22.2 | 5.1 |
| 32 | 40.5 M | 3.9 % | 0 | 173 | 0.0 | 4.3 |
| 64 | 89.7 M | 8.5 % | 0 | 231 | 0.0 | 2.6 |
| 128 | 189.1 M | 18.0 % | 0 | 383 | 0.0 | 2.0 |

128-member original `rs_01M1PQ49DWKX93QMFKAW2DHCX2` (engine `f2952ad`, seal
`8100cedb…`) emitted 4075 claims and retained 0 (`contract_emitted: false`).
#116 is in `main`; a later derivation recovered 4075 / 4070. Those figures
are derivation, never the original seal. A 128-member PANEL still costs about
a fifth of a weekly pool and still needs an explicit
`usage_budget.max_total_tokens` of at least 200 M. #117 is not in `main`.

The 2026-09-07 issue table (31/61/9/2/2/4 rows; 128 exclusive 341 from
receipt `web.exclusive` (now `web.single_origin`); 32/64/128 "retained" counts were emitted
observations) is dated historical in README
[Sizing a run](../README.md#sizing-a-run). 32 and 64 token median/max match
that snapshot. Do not hand-edit either table: regenerate the script.

Six-point width rule: documented default 16, explicit roster wins; depth
before doubling width; 32 for broad coverage from the start; 64 only for
maximal coverage and only once #116 and #117 are in `main`; 128 is not a
default (200 M explicit ceiling); default 50 M ceiling is rule 3.

## Worktrees and the editable install

An editable install (`.pth` into the principal checkout) does not decide which
tree a detached supervisor runs. On Windows the launcher creates the
supervisor with `Win32_Process.Create` and sets `CurrentDirectory` to the
caller's cwd, so `python -m research_swarm` imports that tree. The supervisor
then compares its `engine_identity` with the snapshot sealed at creation and
refuses `ENGINE_IDENTITY_MISMATCH` if they differ — a run that is still
`QUEUED` stays `QUEUED` and the provider is not called. A run that had
already left `QUEUED` is sealed and moves to `BLOCKED`; see
[Upgrading Argus with runs in flight](TROUBLESHOOTING.md#upgrading-argus-with-runs-in-flight).

Launch from the worktree whose commit should execute. `engine.commit` on the
receipt is that tree's HEAD, not the editable checkout's. See
[ENGINE_IDENTITY_MISMATCH](TROUBLESHOOTING.md#engine_identity_mismatch).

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
or replace roster members. With `branch_budget` omitted or `0/0/0`,
`branch_proposals` from a worker are discarded with a warning. A non-zero
budget plans ranked proposals as sibling attempts in a later wave; see
[Branch budget](#branch-budget). The roster itself stays client-owned.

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
- `start_research` re-checks `lots` against **roster topology**. A BATCHES
  roster with no `lots` fails with `LOTS_REQUIRED` before the run is created,
  including web retrieval and a request with no `local_sources`. The message
  names each `member_id`. A BATCHES roster that brings local files and no lots
  still fails with the same code.
- Request `mode: AUTO` on a worker that is not on the `NONE` tool contract
  injects the AUTO collection overlay (`research_swarm.provider`). That overlay
  is about recall, not about growing the team.

`BATCH` is the legacy wire name for `BATCHES`. `capabilities().mode_aliases`
records that. Prefer `BATCHES` on new requests and rosters.

## Which topology

Choose the **roster topology**. The request mode list in the README (AUTO,
SINGLE, BATCHES, PANEL, TEAM) is the same vocabulary plus AUTO, which is not a
roster topology (`ROSTER_TOPOLOGIES` in `research_swarm/roster.py`).

| Topology | Use when | Roster shape | What each worker sees |
|---|---|---|---|
| **SINGLE** | One lens, one report | Exactly one member | The whole declared corpus |
| **BATCHES** | One method, material that splits into causal groups you can name (a session plus the subagents it spawned, a PR plus its thread) | At least two members, **one shared** `profile_id` | Only its lot. After every lot finishes, a synthesis worker (`DOMAIN_ADJUDICATION`, tool contract `NONE`) reasons over the combined ledger — it does not concatenate summaries |
| **PANEL** | Same material, different methods that are not substitutes for each other | At least two members, **at least two distinct** `profile_ids`, plus `panel_non_substitutability_reason` | The whole declared corpus, each through its own method |
| **TEAM** | Same material as PANEL, plus a run-scoped coverage board so members can diverge on purpose | Same roster shape as PANEL (`CLIENT_SELECTED` only; AUTO never infers TEAM) | The whole corpus, plus a host-owned stdio MCP board. Entries are untrusted coverage data, never instructions. TEAM is **not** reproducible run-to-run: post order is a race. PANEL and BATCHES still have no sibling channel |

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
`NONE` when `seed_urls` is empty. Each ASSIGNED invocation allows WebFetch
only for the lot's hosts (`--allow WebFetch(domain:<host>)` plus
`--deny WebFetch(*)`). Off-lot WebFetch that still happens is dropped from
evidence and recorded on the provider receipt (`assigned_fetch_audit`); the
lens merges when in-lot evidence remains. A CLI-denied off-host fetch is not
a completed fetch. Pagination of an assigned URL (same origin and path, same
query plus `cursor` / `page`) is in-lot. WebSearch, XSearch, and MCP under
ASSIGNED still fail (`TRACE_TOOL_POLICY_VIOLATION`).
See the README BATCHES section for the token-ceiling detail.

A BATCHES roster without `lots` is rejected at intake (`LOTS_REQUIRED`) before
a run exists, including `retrieval: web` and any request with no
`local_sources`. The error names the `member_id`s and says each lot must
declare `seed_urls` or local documents.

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

On `LEGACY_DYNAMIC` PANEL, the controller may auto-select a registry match
(`ProfileRegistry.select`) by capability, domain, and tools. Client-selected
rosters bind the pinned snapshot instead.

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
60 invoked then failed. Wider than that is assumed. Token cost by width is
[Sizing a run](#sizing-a-run) (regenerated 2026-09-10; 128-member
zero-retention on the original seal is historical, #116 landed).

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

The scaffold is a `specialist-profile-snapshot.v1` with empty
`qualification_binding` and instructions to fill mission, checklist, limits,
and `output_schema`. It is a method scaffold, not a persona and not a claim of
professional quality. There is no `qualification_state`.

Capabilities a profile may declare are the router set: `DISCOVERY`,
`SOURCE_TRACE`, `PRIMARY_DOC_ANALYSIS`, `SCIENTIFIC_METHOD`,
`QUANTITATIVE_ANALYSIS`, `DOMAIN_ADJUDICATION`, `ADVERSARIAL_CHECK`.

`list_profiles` also surfaces the pinned agency-agents catalog under
`catalogs/agency-agents-candidates-v1/`. Those snapshots are imported source
bundles with provenance. Popularity, an upstream "production-ready" label, or
a merge is not a certification (`research_swarm/agency_agents_catalog.py`).
Two clean-room methods ship in-tree:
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
| `create_profile` | New method, new `profile_id` | One immutable version, pinned by `content_sha256`. Historical `qualification_state` is stripped. |
| `adapt_profile` | Change an existing method | New version (trailing number bumped). `qualification` is reset: empty workloads/run_ids, `qualification_binding: null`, `head_to_head_refs: []` |
| `create_panel` / `adapt_panel` | Same pattern for panel templates | New immutable version; adapt bumps version |

`adapt_profile` refuses adaptations that set `profile_id`, `content_sha256`,
`qualification_state`, `qualification`, or `schema_version`.

CLI equivalents live under `research-swarm profiles` (owner/admin; **not** MCP
tools): `register`, `import-candidate`, `import-candidate-bundle`, `adapt`,
`normalize`. `import-candidate` stores the source bytes and checks
`provenance.upstream_sha256`. `import-candidate-bundle` seals a rebase
directory inventoried by `manifest.v1.json`. `normalize` rewrites live
registry files to the current canonical form (historical
`qualification_state` stripped, `content_sha256` recomputed) and refuses
while any run is `RUNNING` or `QUEUED`. There are no `qualify`, `prefer`,
or `retire` verbs.

MCP `create_profile` / `adapt_profile` call the same registry `register` path
through `ClientCatalog`. Roster.v2 records origin and sharpening, not a
certification state.

## Catalog without states

New writes do not carry `qualification_state`. `list_profiles` has no
`states` filter. Catalog import ignores the historical field and does not
write it. Every new `roster.v2` member carries `lens_origin`
(`authored_for_run`, `registry`, or `catalog`) and `sharpened` (true when
the member `focus` is not the factory text of the profile or panel). Sealed
`roster.v1` members still carry `qualification_state`; readers accept both.

Identity `(profile_id, version)` is immutable on disk and pinned by
`content_sha256`. `adapt` always writes a new version. What the lens
contributed is the [usage ledger](#usage-ledger), derived from sealed runs.

The U3 `live-campaign` CLI keeps stages `C0`, `C1`, `CAPACITY`, `C2`, and
`C3`. There is no `PROFILE` stage.

## Usage ledger

The ledger answers "what this lens did in sealed runs", not "is this lens
good". It is computed on read from sealed run artifacts (roster → member →
`branch:roster:<member_id>` → attempts and research record). There is no
authoritative store. A per-run cache keyed by `run_id` and invalidated by
`seal_sha256` is allowed; deleting it loses nothing.

Keyed by `(profile_id, version)`, segmented by `topology`, with a total, and
split again by `lens_origin` (`roster.v2`; a `roster.v1` member is
`unknown`):

| Field | What it counts |
|---|---|
| `participations` | Sealed runs that included the profile |
| `last_used_at` | `sealed_at` of the most recent of those runs |
| `sources_retrieved` / `sources_inaccessible` | Unique locators on the profile's roster branches |
| `exclusive_sources` | Web URLs that branch brought and no sibling lens in the same run brought |
| `claims_emitted` | `claim_id`s on those branches |
| `claims_kept_by_synthesis` | Those `claim_id`s present in `synthesis.claims` |
| `initial_phase_empty` | From `run-receipt.v1` `initial_phase_empty_by_profile_id` (issue #58) |

A profile with no sealed runs the caller can see returns zeros
(`participations: 0`), not `null`. `get_profile` returns the full
`usage_ledger`. `list_profiles` adds `usage_ledger_summary`
(`participations`, `claims_kept_by_synthesis`, `initial_phase_empty`,
`last_used_at`). `resolve_roster` seals `members[].usage_at_selection`
(participations and claims kept at selection time) and returns
`member_usage` with that summary and `sharpened`. A lens with
`participations: 0` is still selectable; the notice is "esta lente no tiene
corridas selladas". No acknowledgement is required.

The ledger respects catalog visibility (`owner_id` / `visibility` /
`client_id`). An MCP client only sums runs it can see, so the same profile
can show different numbers to different clients. A `private` run of another
`client_id` does not count.

It does not judge quality, rank lenses, or replace the width experiment.
Issue #49 is where search diversity versus per-run `focus` is measured.

## Tool policy

A run may declare which native Grok tools workers may use. Put it on
`research-request.v1` as `tool_policy`. Names are the native surfaces:
`WebSearch`, `WebFetch`, `XSearch`. Omit the field and the current
WEB / ASSIGNED / NONE contract is unchanged.

```json
{
  "search_plan": {"default": "web_first", "members": {}},
  "tool_policy": {
    "deny": ["XSearch"]
  }
}
```

`allow` is optional: if present, the worker only receives those tools
(intersected with the contract). `deny` is subtracted after that. Optional
`members` overlays the same shape per `member_id` from the roster. Unknown
member ids fail closed (`TOOL_POLICY_UNKNOWN_MEMBER`) before a provider call.

The contract is not always WEB outside BATCHES. Declaring `retrieval: none`
(or `--retrieval none` on `research-swarm start`) is what reaches `NONE`
(`research_swarm/controller.py:1584-1589`); attachments with empty `seed_urls`
no longer imply it. BATCHES still infers `NONE` for a lot without seed URLs.
Because `allow` is intersected with the contract, no `tool_policy` can give
search back to a NONE dispatch. `applied_native_tools` on the receipt is
computed from the dispatched tool contracts
(`research_swarm/tool_policy.py:199-217`), so a NONE run reports no tools even
when the request declared an allow list. The earlier inference from
attachments, and the WEB-assumed receipt, were the #124 defect; see
[templates/research-request.template.md](../templates/research-request.template.md).

The host withholds denied tools from the Grok session (`--tools` / `--allow` /
`--deny`, same mechanism ASSIGNED uses to restrict WebFetch). If a worker
still calls a denied tool, the attempt is not accepted: event
`tool_policy_violation` and `failed_branches[].code` = `TOOL_POLICY_VIOLATION`.

The sealed `request.v1.json` stores the declared policy. `final/run-receipt.v1.json`
echoes it as `tool_policy` with `applied_native_tools` (the tools the run
dispatched after allow/deny). Per-source host class (`x`, `web`, `local`) and the run
summary `sources_by_origin` live on the same receipt; see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#sources_by_origin).

## Search plan

New intake seals `research-request.v1.3` with
`search_plan: {"default": "x_first", "members": {}}` when omitted. Choices are
`x_first`, `parallel`, and `web_first`; `members` maps exact roster member IDs
to overrides. A continuation inherits the complete parent object before default
normalization; a supplied object replaces it. Preset caller values replace the
skeleton default. Templates retain member-to-slot overrides and filter them to
the selected slots. Existing sealed requests, checkpoints, profile hashes and
qualifications are not upgraded retroactively.

The plan orders permitted discovery. X-led WEB plans require XSearch and
WebFetch permission, and `parallel` also requires WebSearch; contradictions
return `SEARCH_PLAN_TOOL_POLICY_CONFLICT` before reservations or provider work.
Use explicit `web_first` with a web-only policy. NONE, assigned lots and frozen
corpora acquire no search permission or missing-X obligation. Read requested,
effective, applicability and reason in `runtime/search-plan.v1.json` and the
receipt's `search_plan` block.

The same resolved mode drives initial, method, empty and bounded retry prompts.
Useful output from a missed X-led plan remains retained while the shared
contract-miss allowance repairs it; it is not `INITIAL_PHASE_EMPTY`.
Receipt observations retain first-attempt misses, attempted/completed/failed
native calls and final compliance. `order_unobservable` cannot establish first
action/turn compliance. A merged lens with an unresolved X-led plan appears in
`roster_delivery.search_plan_misses` and is excluded from `complete`, while
remaining included in `merged`.

A later bounded repair failure does not erase an earlier useful merge. Delivery
can be proved by that immutable merged attempt even when the repair branch is
now blocked; failed attempts and their usage remain visible, and `complete`
stays zero while the X-led plan is unresolved. Member summaries use the same
normalized branch constructor as dispatch while retaining exact public IDs.

This partial implementation does not run a host web-follow-up phase.
`capabilities.search_plan.host_web_followup` is `false`; discovery prompts alone
do not establish dual-evidence verification or complete issue #278.

## Branch budget

Lens output already contains `branch_proposals`. On `CLIENT_SELECTED` they do
not change the roster. CLI sub-agents stay off (`--no-subagents`): a nested
Grok session would be invisible to receipts, tool policy, and sealing. The
safe form of lens-driven parallelism is extra attempts the controller plans
itself, each with a profile binding and a receipt.

Put the lever on `research-request.v1` as `branch_budget`. Omit it, or send
`{max_per_lens: 0, max_total: 0, max_waves: 0}`, and nothing changes. A cap
is an integer `>= 0` or `null`; `null` is the only way to say "no cap".

```json
{
  "branch_budget": {
    "max_per_lens": 2,
    "max_total": 8,
    "max_waves": 1
  }
}
```

When any field is non-zero or `null`, after a wave merges the controller ranks the
merged proposals (dedup by question; drop duplicates of an existing branch),
and plans up to the budget as sibling attempts in a **new** wave. Each
inherits the proposing lens's profile unless the proposal names a roster
`role` (`member_id` or `profile_id`). A sentence in `role` is not a roster
id: the planner inherits the proposer and records
`role_binding: unresolved_role_inherited` on `branch_proposal_planned`.
`unknown_role` remains only when the proposer itself has no roster binding.
`focus` is the proposal objective.
The branch genealogy carries `proposed_by: <attempt_id>`. Proposals beyond
the budget are followups with `kind: branch-proposal`. Events:
`branch_proposal_planned` / `branch_proposal_skipped`. The receipt echoes
`branch_budget` and `proposals: {emitted, executed, skipped_by_reason}`.

If a branch has `root_claim_id`, its worker may return at most one claim
with `parent_claim_id: null` to adjudicate that root. Novel claims name a
parent from the known or returned claims. The worker receives this contract
on initial and retry prompts; multiple unparented claims still fail merge
with `AMBIGUOUS_ROOT_CLAIM_ADJUDICATION`.

A zero on an individual cap means **zero**, including once the budget is on:
`{max_per_lens: 0, max_total: 0, max_waves: 1}` plans nothing and every
proposal is skipped with `over_per_lens`. "No cap on this axis" has to be
spelled out as `null` (`{max_per_lens: null, max_total: 8, max_waves: 1}`
plans up to eight in total, with no per-lens ceiling). A key left out of the
budget object defaults to `0`, so a partial budget is fail-closed. All zeros
remains off, and the receipt echoes `null` where a cap was declared absent.

## Adversarial verification

Omitted `verification` is off. `mode: adversarial` is an optional post-merge
wave: sampled unique propositions (#125), packed into a few verifier attempts
(not one call per claim). The verifier profile is pinned on the request and
must differ from discovery roster profiles; it does not change panel width.

Receipt layers stay separate. `pre_verification` is the #137 vector plus
`n_web_exclusive` from before the wave. `verification.survival` reports
confirmed/refuted/unverifiable **among sampled claims**. Unsamped claims are
coverage (`unsampled`, `coverage`), not refuted. `confirmed` and `refuted`
require a retrieved source on the verifier attempt; otherwise the host records
`unverifiable`. `verification_class` (`only_x` / `x_verified_web` / `only_web`)
is a reporting stratum, not a truth proxy. The frozen contract schema is
unchanged: verdicts are strings in `synthesis.limitations`.

```json
{
  "verification": {
    "mode": "adversarial",
    "sample": {"max_claims": 8},
    "budget": {"max_attempts": 2, "max_claims_per_attempt": 4},
    "profile_id": "verifier-profile",
    "profile_version": "1.0.0",
    "profile_content_sha256": "<64-hex>"
  }
}
```

## Capability usage

Every sealed `final/run-receipt.v1.json` carries a derived `capability_usage`
block. It does not call the provider. Native call counts are the same
`sources_by_origin.tool_calls` already on the receipt; declared allow/deny stays
on `tool_policy`. The block answers, per run, whether each authorised surface
was used: `WebSearch` / `WebFetch` / `XSearch`, paper-search MCP tools, lens
`branch_proposals` (emitted / executed / skipped), `continue_research` depth,
owner questions, whether a `tool_policy` was applied, requested vs effective
mode, source kinds including PDF local files, TEAM (available only on a
`CLIENT_SELECTED` TEAM run; PANEL/BATCHES keep `available: false`),
and `search_result_urls_seen` (unique URLs returned by WebSearch/XSearch
before any fetch). The block also copies `roster_delivery` from the receipt.

A receipt sealed before this field is still auditable: `research-swarm campaign
audit` derives the same block from `runtime/events.v1.jsonl` and marks
`derived_from_events`.

## Receipts

Every sealed `final/run-receipt.v1.json` carries `roster_delivery`
(`roster-delivery.v1`): `declared`, `merged`, and `lost_members`. The count
is MERGED member branches versus the sealed roster, never completed
attempts. A full panel has `lost_members: []`. The same block is copied onto
`capability_usage` and onto MCP `get_research`. When anyone is missing,
`report.md` and `brief.md` open with `ROSTER PARTIALLY DELIVERED`. There is
no `COMPLETED_WITH_ISSUES` terminal state.

```text
research-swarm campaign audit RUN_ID [RUN_ID ...]
research-swarm campaign audit --state COMPLETED --since 2026-09-03
```

Stdout is JSON (`campaign-audit.v1`) with a markdown `table` (authorised vs
used) and `unused_capabilities` (each unused authorised surface plus the run
ids where it was available and never exercised).

## Campaign closing

A campaign is incomplete until its closing comment includes both of the
following. Paste the audit table; do not summarise it from memory.

1. The `campaign audit` table for that campaign's run ids.
2. At least one **improvement claim** per unused capability, phrased as a
   testable experiment, or an explicit "not applicable" with the reason.

Template:

```markdown
## Campaign close

### Audit
<paste payload["table"]>

### Unused capabilities
<paste payload["unused_capabilities"]>

### Improvement claims

#### <capability>
- Arm: <what changes>
- Cells: <what is held constant vs varied>
- Frozen metric: <what the next receipt must show>
```

Example claim (XSearch authorised, never called):

```markdown
#### XSearch
- Arm: X-first focus vs web-only `tool_policy.deny: ["XSearch"]` on the same question
- Cells: identical roster, seeds, and engine; two runs
- Frozen metric: `capability_usage.tools.XSearch.calls` > 0 on the X-first cell;
  `sources_by_origin.x.retained` on that cell exceeds the web-only cell
```

"Not applicable" is allowed when the capability could not have been exercised
on this material (example: paper-search on a run whose question has no
scholarly record). The reason has to name the evidence, not the intention.

Closing without this section is incomplete even if every run is `COMPLETED`.

## Self-question arm

Every campaign includes one standing cell whose research question is the swarm
itself: what these receipts say the engine should change next. The audit JSON
is local material (`local_sources`), not operator prose. Lenses on that cell
emit the improvement claims; they seal like any other claim and are ingested
with `continue_research` if the campaign has a depth round.

The cell does not replace the closing template. It produces the claims the
template requires, so a campaign that skips this arm still has to write them
by hand — and that is the failure mode this page exists to stop.

## Self-improvement loop

**Owner policy, 2026-09-12 (not runtime enforcement):** new research in this
project must address Argus itself, focused on the unresolved decision in the
specific issue. Before spending, record that question, the evidence that could
change the decision, the acceptance criterion, marginal value and estimated
cost. Reuse prior evidence and offline evaluation when sufficient. The current
weekly allowance ceiling is 80% total used, not a spending target; this policy
does not schedule or authorize repeated runs.

Before proposing new machinery, inventory existing Argus artifacts and compare
native mechanisms, official documentation and maintained public implementations
for the same problem. Retain sources through the swarm for decision support;
record reuse, compatibility, maintenance/license constraints and the actual gap.
Search for counterevidence as well as support. Reuse, adaptation, no build and
inconclusive are valid outcomes; failure to find an implementation is not proof
of absence. Adapt roles and instructions to the issue. Heavy web output can be
an initial lead set, but cannot replace retained evidence or canary validation.
The native copy path (conversation `load-responses` JSON preferred; Markdown
export omits agents and queries; PDF as image backup) is
[`templates/heavy-web-handoff.md`](../templates/heavy-web-handoff.md). Do not
edit existing grok.com custom agents in place; add dedicated ones and restore
the prior team selection. Refs #158.

Design-law research is paused by the owner. Existing sealed results remain
historical evidence. Changing to an issue-focused topic requires a comparable
reference for that topic before claiming improvement; do not pair it with an
old design-law cell. A live canary must exercise the affected behavior: a report
about Argus alone does not demonstrate that the implementation works. Report
evidence, decision, limitations and pause/completion status on the issue.

`research-swarm loop` is a host loop, not a research run. The cheap gate is
the suite. The expensive gate is a **comparable metric**, not “COMPLETED with
at least one claim”.

Two measurement paths, chosen by the files the turn touched:

1. **Offline** — `research_swarm/contracts/`, `publication.py`,
   `research_record.py`, `proposition_identity.py`. Replay the frozen
   sealed-run set (`scripts/eval_frozen_manifest.py` /
   `research-swarm eval --manifest`). No provider call. Output must not
   overwrite a sealed tree.
2. **Live** — controller / provider / service / the rest of
   `research_swarm/` except the innocuous whitelist. The canary run is
   compared only if the request is equivalent to the reference (same
   question, topology, width, profile ids, seed URLs). A mismatch is
   `not_measured`, never `improved`.

The vector is `contract_emitted`, `retained_claims`,
`verified_retained_claims`, `sources_retained`, `unique_propositions`.
`retained_claims` are claims in the published contract. 
`verified_retained_claims` are those published claims that still have an
eligible adopt/reject packet under `contracts/eligibility.py` (material
source, retrieved, complete citation). Origin labels such as `only_web`
do not count. `sources_retained` are source ids cited by published
claims, not the whole `result.sources` list. Keep/revert uses **only**
`verified_retained_claims`. Extra unverified claims cannot produce
`improved`. Dropping an emitted contract is `regressed`.

The set verdict is conservative: one `regressed` cell makes the aggregate
`regressed` even if another cell improved. Sums are diagnostic, not the
keep/revert rule. Any `not_measured` cell makes the set `not_measured`.

`verdict` ∈ {`improved`, `unchanged`, `regressed`, `not_measured`}.
`regressed` fails the expensive gate. `unchanged` for `stagnation_k`
turns stops the loop. `not_measured` is `required_not_run`.

Exit codes from `research-swarm eval` / `scripts/eval_frozen_manifest.py`:

| verdict | exit |
|---|---|
| improved | 0 |
| unchanged | 1 |
| regressed | 2 |
| not_measured | 3 |

Live comparison reads `request.v1.json` and `roster.v1.json` through the
seal-anchored inventory (same helper as replay). It compares question,
deliverable, local sources, seed URLs, topology, and each member's
`profile_id` plus `focus`. Same profile with a different focus is not
equivalent. The catalog sqlite is not the source for that comparison.

### Freeze and refresh the manifest

`scripts/data/eval_manifest.v1.json` lists the 16 / 32 / 64 same-question
runs from `scripts/data/issue138_usage_ids.json` and the catalog-recorded
seal digest. It holds numbers, not claim text. The archive stays local.

Baseline numbers are the **replay at `engine_commit`**, labelled
`derived_from_seal`. They are not the original seal’s retained count
(32 and 64 originally retained 0). After an accepted change:

```text
python scripts/eval_frozen_manifest.py --manifest scripts/data/eval_manifest.v1.json --runs-dir %LOCALAPPDATA%/ResearchSwarm/runs --out <outside-the-seal>
```

Copy the per-run current vectors into each run's `baseline`. Set
`engine_commit` (and `distribution_tree_sha256`) from
`capture_engine_identity()` of the engine that ran the freeze — that is
HEAD **before** the commit that stores the numbers, never a hash of the
manifest itself and never the original seal's engine. If the tree is
dirty, record `dirty: true`. Pytest never replays 16 / 32 / 64.

`research-swarm loop --eval-manifest scripts/data/eval_manifest.v1.json`
is how the loop consumes that file.

## After start

`capabilities().poll_after_ms` is 2000. Poll `get_research` no faster than
that. Closing the MCP stdio process does not stop a run.

Terminal states include COMPLETED, FAILED, BLOCKED, CANCELLED. FAILED and
BLOCKED usually keep the ledger; see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#reprocessing-a-failed-run).

`cancel_research` sets `cancel_requested`. A live supervisor terminates that
run's in-flight worker process tree within about one second; the termination
call is bounded by 30 seconds. The run seals `CANCELLED` without waiting for
the attempt, and each cut attempt keeps the usage flushed before the cut.
`get` keeps showing `cancel_requested`. When the supervisor lease is missing
or expired, the next `get` or `list` seals `CANCELLED` and does not start workers.

Canonical product: `final/research-record.v1.json`. Read its `claims`, `sources`,
and `gaps` arrays; these are not separate JSON files. Terminal finalization also
writes `final/controller-result.v1.json`, `final/report.md`, and
`final/run-receipt.v1.json`. A COMPLETED preset run adds `final/brief.md`.
`final/shared-research-contract.v1.json` is present only when a contract was
emitted; `final/issue-packet.md` is written when branches failed.

A CANCELLED run's record keeps the accumulated claims, sources, evidence, gaps,
and follow-ups, including work from members that finished before cancellation.
It does not imply every member finished. Without an emitted contract, its
`synthesis` is `null`; cancellation does not mean an empty ledger. `verify_run`
checks the seal; it is not a substitute for reading claims and sources.

## What this page does not settle

| Topic | Status |
|---|---|
| Live provider capacity for a roster wider than 2 | Unverified. Issue #49 |
| Whether method text or per-run `focus` drives search diversity | Unseparated in the archive. Issue #49 |
| Controller-owned AUTO from MCP or CLI | Not exposed. Python keyword only |

Checked against: `research_swarm/mcp_server.py`, `client_catalog.py`,
`roster.py`, `service.py`, `controller.py`, `routing.py`, `profiles.py`,
`builtin_profiles.py`, `agency_agents_catalog.py`,
`catalog.py` (capacity profile and visible runs), `usage_ledger.py`,
`capability_usage.py`, `context_budget.py`, `cli.py`, `intake.py`, `lots.py`,
`live_execution.py`, `models.py`.
`branch_budget` is intake + controller + receipt; CLI sub-agents stay off.
)
