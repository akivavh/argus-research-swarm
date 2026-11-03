# Implementation sequence and red-first tests

Slices 1–2 were authorized after proposal review and are implemented in this
uncommitted offline cut. Slices 3–4 remain a file-level plan requiring review
and authorization. Do not edit unrelated defects encountered during implementation.
If a shared gate is broken, report the exact blocking dependency before adding
feature code. Do not suppress, skip, delete, or weaken tests.

## Planned file changes

| Files | Minimal intended change and evidence of need |
|---|---|
| `research_swarm/models.py`, `intake.py`, `usage_budget.py`; new `schemas/research-request.v1.3.schema.json` | Add/canonicalize sealed plan and accept v1.3; old schemas stay immutable. Current allowlist and model lack the field. Keep plan helpers local to intake/controller unless a demonstrated import cycle requires a tiny dedicated module. |
| `research_swarm/service.py`, `mcp_server.py`, `cli.py` | Validate member references after expansion, return applicability notices, inherit continuation plan before default normalization, expose request semantics/capabilities, and emit receipt blocks. Pass request JSON through existing entrypoints; no extra orchestration API. |
| `research_swarm/roster_template.py`, `team_presets.py`, `builtin_profiles.py`; request/template documentation | Apply defaults to newly generated artifacts, remap member-to-slot overrides, pass request-skeleton plans, preserve explicit requirements/pins. New content gets new version/hash, never edits to already-selected registry profiles. |
| `research_swarm/provider.py` | Add resolved plan/phase identity to invocation, plan-aware method/system/first-action/execute-now/fresh-session prompts, first-turn trace observations, host-follow-up prompt scoping. Preserve #266 support closure and #268 native-X command behavior. |
| `research_swarm/controller.py`, `adversarial_verification.py` where its existing phase packing is reusable | Resolve owner inheritance/applicability, record plan misses without calling useful results empty, share bounded retries, freeze all follow-up targets, schedule host batches per member before verification/synthesis even with proposal branch budget zero, add phase-scoped target ID/text whitelist to ordinary packet merge, checkpoint every target outcome. No new scheduler/framework or claim-by-claim default. |
| `research_swarm/roster_delivery.py`, `source_origin.py`, `capability_usage.py` | Add derived member/phase plan completeness and counters. Reuse existing origin/qualification predicates; no new classification shortcuts. Keep policy exclusions distinct from tool misses and useful delivery distinct from compliance. |
| `research_swarm/usage_budget.py`, `service.py`, existing dispatcher/cancellation controls | Future host phase: extend existing estimate/reservation inputs and reuse budget/cancellation/dispatcher controls. Integrate #275 infra-retry ledger accounting after review; no new generic admission module. Current slices only accept the new request schema in usage-budget normalization. |
| `research_swarm/catalog.py`, `capacity_live.py`, `provider.py`, capacity-pack fixtures/docs | Permit known exact v1/v2 contract identities, make new v2 execution/evidence checks agree, retain old validation semantics, prove X independently before advertising it. No live calibration in this planning task. |
| `research_swarm/contracts/compiler.py`, `research_record.py` | Prefer no schema change. Only add existing-form limitations/follow-up projection if current outputs would omit phase coverage. Reuse all authority, source closure, ledger and subset gates. |
| `scripts/replay_sealed_run.py`, receipt/campaign audit projections | Preserve plan/member/phase metrics and basis through offline replay. Old missing fields remain historical absence; no mutation or invented default on old runs. |
| `docs/operating-model.md`, `docs/TROUBLESHOOTING.md`, `templates/research-request.template.*` | Explain modes, exclusions, inheritance, cost, miss reasons, unresolved outcomes and read-back. Remove obsolete ADR reference only with a real replacement source, not an invented ADR. |

Do not broaden into live-registry normalization, credentials, GUI, provider
replacement, a new workflow, or arbitrary profile rewrites. Rebase/recheck the
separate #275 integration before choosing its interface.

## Red-first matrix

Add focused tests before production changes and capture the failure that shows
the missing behavior on the pinned base. Use ScriptedProvider/injected runners
and temporary archives; prohibit real subprocess/provider invocation in these
new tests. Verify each new test fails for its intended reason, not bad fixtures.

| New focused test group | Required failing examples / acceptance observation | Existing suites to retain |
|---|---|---|
| `test_issue_278_search_plan_intake.py` | Omitted/new defaults x_first; all three enums; member override with repeated profile; null/unknown keys/IDs rejected; roundtrip canonical bytes; v1.3 schema agrees; same idempotency key + changed plan conflicts. | isolation intake, roster contracts, CLI/MCP, #189 presets, #249 templates |
| `test_issue_278_plan_inheritance.py` | Continue inherits complete parent plan before normalization; explicit replacement; changed roster + stale member fails; legacy continuation default notice; old replay/checkpoint no retroactive X requirement; template slot remap/reduced width; preset caller precedence. | continuation ceiling/#224, #230, checkpoint recovery, replay sealed run |
| `test_issue_278_plan_permissions.py` | NONE, ASSIGNED, frozen corpus keep zero X/no missing-X retry with requested/effective/reason; WEB X-led + X-denied global/member policy rejects before reservations/call and names explicit web_first route (including default X-first); allowed lists cannot expand grant; parallel with denied WebSearch rejects; no host fetch bypass; direct controller obeys same rule. | runtime policy, #124, #262, #268, tool-policy source origin |
| `test_issue_278_plan_prompts.py` | Initial system/method/first action and zero-tool execute-now, resume/fresh-session text use sealed plan; X starter operators stay in X calls; parallel asks both; web_first does not acquire X obligation; pinned profile/hash unchanged. | #184/#205/#211/#269 prompt and retry tests |
| `test_issue_278_plan_retries.py` | Web-only but useful X-led output is retained, original miss recorded, X retry scheduled; no fake INITIAL_PHASE_EMPTY; parallel retry both channels; five shared contract attempts exhaust once; denied/unsupported X not omission; failed X vs successful-empty X distinct. | #269, #270 required-tool ledger, empty-payload/partial roster, usage/cancel tests |
| `test_issue_278_trace_order.py` | X first with later web passes; web before X fails initial x_first; both first-turn tools pass parallel; one later does not; unobservable turn/order is unknown; known variants normalize to XSearch; attempted vs failed/returned preserved without double counting. | runtime adapter trace tests, #196/#223/#284 invocation usage |
| `test_issue_278_host_web_followup.py` | Proposal branch budget zero still executes default host pass without changing that budget; multiple only_x targets enter one per-member batch; every exact target ID/text preserves original claim and X plus new web packets; policy boundaries keep members separate; changed text stays child/unresolved; unwhitelisted known ID cannot be aliased. | #108, #119, #125, claim-parent canonical, adversarial verification |
| `test_issue_278_followup_outcomes.py` | Failed/uncited/unretrieved/rejected/local/X-mirror web-like rows never verify; contradiction separately refutes; conflicting decisive packets survive; no source produces gap; omitted target keeps its gap; host-phase proposals do not spawn another wave even with a positive proposal budget; skipped/unsupported/closure outcomes explicit. | #119, #277, source graph/collision, frozen compiler |
| `test_issue_278_followup_closure.py` | Multiple targets with peer-canonical support, claim parents, X mirror→linked web, versioned source all appear in closure; full member batch is tried first; chunk only at measured byte limit and preserve every target; irreducible closure blocks before provider; no spoofed proposed_by. | #266 controller/evidence/budget tests |
| `test_issue_278_followup_control.py` | Cancel before dispatch and in flight; budget reservation shared across discovery/empty/X retry/follow-up/verifier; missing usage halts; no follow-up fanout beyond common admission; no duplicate call after checkpoints; ambiguous RUNNING blocks; staged output merged once. | #120 reservations, #138 usage, #243 cancellation, #275 readiness tests when integrated |
| `test_issue_278_receipt_metrics.py` | Per-member tool/phase/first-attempt/final counts; all raw attempt stop reasons remain; source dedup and shared propositions produce unions at run level; published-subset counts exclude omitted rows without erasing target history; refuted_web not x_verified_web; origins use #277 mirrors. | #108/#119/#125/#270/#277, capability usage, replay |
| `test_issue_278_capacity_contract.py` | v1 remains readable/exact; new v2 identity/hash works; v1 evidence cannot qualify X; WebSearch-only help cannot claim X; unknown variant/model/trace mismatch blocks; immutable legacy profile/pack hashes; new profiles reset qualifications. | capacity/live-boundary tests, builtin/specialist profiles, runtime preflight |

For control/failure tests assert provider-call counts and retained artifacts,
not only resulting state. A monkeypatched provider that throws if touched proves
permission/intake/closure failures occur before dispatch. For evidence tests
use known retained bytes and the production compiler/validator, not a fabricated
`verified: true` fixture. Test the published read-back as well as controller data.

## Implementation slices and stopping conditions

1. Intake/schema/inheritance plus red tests. No provider behavior change yet.
2. One resolved plan across prompts, trace observations, #269 retry selection,
   #270 reporting and exact policy exclusions. Verify no profile hash mutation.
3. Finite per-member batched follow-up phase with canonical closure, existing budget/dispatcher controls,
   cancellation, and evidence merge. Stop if #275's shared interface is not ready;
   do not activate its separate worktree or duplicate it.
4. Receipt/published-subset/replay counters and contract migration with honest
   legacy qualification scope. Add runtime X capability proof only when available.
5. Run focused offline tests, full `python scripts/verify_gate.py`, then the
   separately authorized comparable live acceptance in the next document.

A flaky result requires instrumentation and 20 green gate runs under repository
policy; no skip/xfail. No live canary means the future run-affecting change is
not merge-ready, even if all offline tests pass. No commit/PR/merge/close is
authorized by this planning document.

## Proposal validation (before code)

Actual validation on 2026-11-03:

- Scope read-back: six new Markdown files under `docs/proposals/issue-278/`;
  no tracked production, test, lock, credential, or configuration change.
- Relative links resolve, the JSON fragment parses, referenced local integration
  ranges exist, and all six files are below 500 lines. No trailing whitespace;
  `git diff --check` has no errors (untracked Markdown also checked directly).
- Initial `python scripts/verify_gate.py` could not run the suite: the system
  Python lacked the declared test dependency `hypothesis`. A collection-only
  diagnostic named `tests/test_issue_274_validator_properties.py`; this was an
  unprepared environment, not a demonstrated code defect or a green result.
- `uv sync --locked --extra test` prepared this worktree's own ignored `.venv`.
  `uv run python scripts/verify_gate.py` then exited 0 with no block output.
  The read-back receipt reports `passed: true`, `collected: 1470`, at
  `2026-11-03T01:27:01.913223Z`. Collected is not a claim that every item passed
  without any existing skip; no new test was skipped or altered by this task.
- No provider/model call or live canary was performed. The #278 red-first tests
  above were then a future matrix, not claimed as executed at proposal time.

## Partial-cut validation

Slices 1–2 now cover request v1.3/canonical member overlays, policy conflicts,
preset/template propagation, whole-object continuation inheritance, upgrade
idempotency, old sealed checkpoint/queued-run execution, plan-driven initial and
retry prompts, honest trace-order uncertainty and bounded useful-result repair.
The tiny `search_plan.py` module centralizes those shared rules across intake,
catalog, service, controller and provider; it runs no work and grants no tool.
Profile bytes/qualifications, raw traces, first misses and existing retry cap
remain intact. Delivery reports useful-but-incomplete X-led output separately.

Red-first evidence was obtained before each behavioral change, including the
original 20 failures, legacy replay/inheritance, old queued execution,
preset/template/schema propagation, useful-output repair and direct provider
grant intersection. The new tests use scripted/injected providers and temporary
archives only. Existing WEB/control fixtures explicitly select `web_first`
where needed to preserve their original objective; no assertion/test was
removed, skipped or marked xfail.

The focused #278/#268/#269/#270/#266 group passed **62 tests**. The full gate
then passed at 1,513 collected tests, and a later gate passed at 1,514 after
the remaining input-boundary case. Review reproduced two further failures:
untrusted nested result coordinates could spoof plan compliance, and template
expansion could change a legacy replay's apparent payload. Both were corrected;
the new #278/template focused group passed **62 tests**. Real proposal-child
paths with `x_first` and `parallel` member overrides passed without a production
change: their existing roster binding preserves the retry channel. No speculative
fix was added. The previous `uv run python scripts/verify_gate.py` exited 0 with
no block output. Receipt read-back: `passed: true`, `collected: 1518`,
`at: 2026-11-03T03:21:25.692917Z` (48 more collected than the 1,470 baseline).
The native receipt/parser regression group plus template replay passed **130
tests**; `git diff --check`, proposal relative links, template intake/schema and
new Markdown whitespace checks also passed. Earlier
diagnostic failures exposed two deterministic terminal-outcome persistence
paths: the new metadata must be present before sealing and retained during
staged merge/error enrichment. Those paths were corrected without weakening
catalog immutability checks. No unrelated defect is claimed fixed.

A second review reproduced three further boundaries as **8 failing cases**
with 12 passing controls before production edits: exhausted empty repair lost
an existing delivery; normalized public IDs lost their primary plan summary;
fresh WebFetch recovery retained the failed method. The repair derives delivery
from the immutable useful merge, leaves failed branch/attempt statuses and usage
intact, counts every repair observation without erasing the first miss, reuses
the existing branch-ID constructor, and recognizes the existing fresh-session
WebFetch prefix. It changes no grant or retry cap. A real checkpoint interruption
after the useful merge resumes without duplicate work, retains the exact sealed
attempt, and emits a verifiable one-claim partial contract with five receipts,
`merged: 1`, `complete: 0`, and the plan miss. An all-empty control still blocks
with zero delivery. The corrected #278/delivery/required-tool/fresh-session group
passed **52 tests**. One full gate on the frozen corrected code exited 0 with
no block output: `passed: true`, `collected: 1530`,
`at: 2026-11-03T04:10:32.040315Z`. No test was removed or skipped. The corrected
cut received independent re-review before local integration; host/capacity work
remains deferred.

Independent re-review matched all 41 physical worktree files and the receipt
above to full-diff fingerprint
`1ee988cc2a27b32eccf4342a5d14589175045fc5765d93133e583434dfdebca7`.
Seven controls reproduced useful-output preservation after four empty repairs,
all four public-ID cases, and fresh-session method bypass for both WebFetch-only
and WebSearch/WebFetch grants. No further blocker was found in those three
defects. These are physical-file/diff hashes, not claims of identity with Git's
LF-normalized blobs. This documentation-only review record does not change the
tested code or require another suite run. A local commit is authorized; #275
integration still requires its own interaction tests, gate and review.

## Local #275 contract integration

The reviewed slices were committed locally as `df1073f19b83f05ea78dc07778c064a83475bc7e`.
A follow-up local commit, `6b13744df853536d93203ee13f960d1974ec0350`, normalizes only
the new request schema's Git-blob line endings. Its parsed JSON is identical;
canonical semantic SHA-256 is
`e8d9b8ef8bb1c6bb546c08028c885cdd046d86b8c5cf13f625693c523acf4fdf`.
No production behavior changed and no suite was repeated for the review paragraph.

Local integration of published #275 cut `62dfdee1ce089e3bd47869c09194e95a0f17dc54`
keeps search-plan and operator-configuration archive writes, both interfaces'
imports, strict native readiness/PromptIdentityBound checks, usage retained
before proof errors, terminal archive reads without a runtime, and all eleven
captured failure artifacts. It activates no operator manifest or executable.
The existing source/candidate contract stays opt-in. No new search-order auditor
is added: generic coordinates remain untrusted, and parallel/dispatch order
remains unknown without a proven native contract.

The combined related Python group passed **169 tests**, including nine new
interaction cases. Mixed plan/empty/MCP failures retain five genuine attempts
and one shared infrastructure slot, original useful evidence/receipt/usage,
exact plan/grant/method identity across the infrastructure resume, and the first
plan miss. The existing last-slot `REASSIGNMENT_EMPTY` remains terminal; it is
the fifth genuine attempt, not a sixth retryable-miss code. Explicit fixture
token values are synthetic observations, not live MCP cost estimates.

Two integration gaps were reproduced before their corrections: completed-run
aggregation dropped `mcp_infrastructure_retries` (instrumented before/after the
boundary), and pre-v1.3 replay omitted the original operator configuration from
its digest (service and catalog both failed). Aggregation now retains that same
ledger key; the replay reconstruction includes only the actual operator-supplied
configuration, preserving old request/binding bytes and rejecting changed or
omitted bindings. No budget layer, cap, native proof rule or binary selection
mechanism is replaced. The #275 ledger correction is coordinated with its
own reviewed commit before final integration verification.

The canonical #275 retention correction is approved commit
`913617fbccc6dc862de3017e0e25c53e21a92e0d`. Its exact production key and retained
evidence are included locally. Its new web-evidence regression first failed in
this combined tree with three calls instead of two because the new X-first
default added discovery repair. Only this integration fixture now explicitly
selects `web_first`; every MCP/UUID/usage/checkpoint/seal assertion is preserved.
This fixture interaction is not a demonstrated production failure of X-first.

Forty inherited evidence files trigger Git whitespace diagnostics. Every one
has the identical blob as published cut `62dfdee1`; retained patch/log bytes
are not normalized. Source, tests, schema, templates and owned documentation
pass their separate whitespace check. The single final integrated gate exited
0 with no block output: `passed: true`, `collected: 1628`,
`at: 2026-11-03T05:07:39.785512Z`. The frozen physical code/test checksum is
`e46816e14480a726b104506784ffae7b0f39b191d7bacf2085b824bd046476bb` across 287
tracked source/test/schema/script files. The canonical regression's one-line
fixture adaptation passed separately, and no general focused group was repeated
while waiting for the approved #275 commit. Local merge genealogy is completed
only after this verification; publication and host/capacity work require the
next review.

Deferred: host target manifest/batches/evidence merge, follow-up budget estimate,
capacity/X preflight proof and complete phase/published-subset metrics. No
provider call, host phase, calibration, canary, registry/configuration change or
Git publication was executed. Offline success does not make issue #278 complete
or authorize merge.
