# Implementation sequence and red-first tests

Slices 1–2 and their local #275 integration are committed and reviewed. Slice 3
is authorized and implemented in the current uncommitted offline cut from
`344b6fcd`; slice 4 remains separately owned work. The matrix below preserves
the original plan. Do not edit unrelated defects encountered during implementation.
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

## Slice 3 offline implementation and review boundary

The parent review accepted base `344b6fcd8da21628916b804753eacab6f74dbacd`,
its 1,628-test gate and both original interfaces. Host work is a separate,
uncommitted delta. No runtime candidate, manifest, binary, registry, credentials,
governance or other worktree is activated. No real provider/canary/calibration,
push, PR or GitHub mutation was performed.

The controller now freezes every eligible X-led member's only-X target, then
uses its existing branch/attempt/dispatcher/checkpoint path for a finite batch
per member. Proposal budget zero still permits the pass. Byte splitting occurs
only after measuring the existing complete renderer and #266 closure; a single
irreducible target is explicit and never dispatched. Chunks retain one active
unit per member. Native MCP retry allowance is shared with its discovery/child
binding, with no new empty/contract retry ladder or recursive host proposals.

Invocation phase purpose intersects the original member grant with the two web
tools, suppresses inherited discovery-X requirements and preserves exact profile
pins. The narrow target ID/text-hash binding appends packets to the original
claim; changed text remains a child. Duplicate IDs use the existing worker
validator. Eligibility additionally reuses primary-world authority and verified
origin-byte rules; neither a verdict, page fetch, weak source nor mirror verifies
the target. Useful discovery and raw first misses/receipts remain intact.

Two material decisions followed demonstrated reds. Equal X/web-primary bytes
need distinct retrieval provenance in this host phase: preserve both source
identities and original X authority/packets, retaining shared hash accounting
without claiming independent corroboration. #125's native proposition ID can
change when evidence scopes expand. Preserve original/latest IDs and publish
the final research-record ID with an explicit transition; do not modify native
hash/group/relink algorithms or label an intermediate value final.

`web_followup` histories/metrics survive checkpoints and are emitted as the
`web-followup-v1` artifact and receipt block. They retain original/new packet
IDs, member/phase usage, first use/miss, unresolved/access/closure causes and
the published subset. Run counts use source/claim/final-proposition unions;
member overlaps are not added together. Unobserved native order, provider-call
count or token total remains unknown. PLANNED alone is not execution.

Host cost is not measured. Existing usage estimation keeps a positive known
discovery/shared-retry component but exposes a null complete projection and
unknown sufficiency. Existing campaign/cell guards reject
`HOST_COST_UNMEASURED` before reserve/dispatch, even without a token cap.
`live_campaign.py` only preserves this estimate metadata into that guard;
no published schema or budget/ledger layer is added. Potential member groups
precede discovery; actual target/chunk counts follow manifest freezing. The
configured historical token pool is not native weekly credit quota.

Initial test scaffolding errors were corrected before counting behavioral
failure evidence. The valid original eight host cases failed against an isolated
copy of the reviewed base and then passed. Later reds covered actual-byte
packing, budget/cancel, nonmaterial and nonprimary authority, exact retrieval
provenance, unchanged X authority, first-miss/infra interaction, checkpoint
execution attribution, nullable estimates and proposition transition. Existing
duplicate-ID/closure/ambiguity controls were reused rather than replaced.
The earlier expanded group passed 141 tests before subsequent changes; it is
not evidence for the final cut. Seven historical estimation/prepare fixtures
then failed because default X introduces unknown host cost; explicit
`web_first` retains their original numeric-budget/replay objectives and every
assertion. That group passed 31 tests. A whitelist fixture was scoped to distinct
pages after instrumentation showed shared-URL changed-body version aliasing;
its purpose is target authorization, not a global version-dedup repair.

Final focused/gate results and physical fingerprints are recorded only after
the corrected code is frozen. Capacity provenance and native ordering remain
separate pending work. Offline success does not authorize publication, live
spend, or issue closure.

Before freezing, review reproduced a width-only roster with a WEB-first default
and an X-led member override incorrectly reporting a complete estimate. Four
red estimate/prepare cases (X-first/parallel, token cap present/absent) now keep
the potential group count unknown and reject admission, without fabricating
member IDs. The first final focused attempt then reported 232 passed and two
failures: mixed unclassified/known-origin rows caused the new class counter to
sort `None` with strings. Both existing #125 regressions and an added mixed
counter control pass after using the explicit `unclassified` label. The failed
focused log is preserved separately; it is not described as a green run.

The corrected final focused group passed **235 tests** in 35.41 seconds.
The full `uv run python scripts/verify_gate.py` then exited 0 without block
output. Receipt read-back: `passed: true`, `collected: 1694`,
`at: 2026-11-03T07:18:50.168589Z` (66 more collected than the integrated base).
The frozen physical code/test/schema/script/dependency checksum is
`8b3e753278a5f71e7c48f469d393a9cd8e6c66595bcf9458b7031bb09118a619`
across 293 files; read-back after the gate found no changed file. These are
physical hashes, not claims of identity with Git's LF-normalized blobs.
The maintainer independently reproduced all four unknown-roster overlay/cap
combinations and the accepted WEB-first positive control, with no provider or
source edit. The final paragraph is documentation-only and does not change
the tested code. This cut remains uncommitted for review; no LIVE acceptance,
capacity candidate integration or publication is implied.

## Derived-metrics review delta after the 1,694-test cut

The independent review found two material projection defects after that gate;
the earlier gate/checksum remain evidence for their previous cut only. Repeated
full-session traces were counted by attempt rather than native session/call
identity. A retained native pre-prompt timeout receipt also incorrectly marked
every target executed despite its validated negative submission proof.

Only `web_followup.py` and two new regression modules change executable code in
this review delta. Eight union failures and one sealed-service timeout failure
were demonstrated before their corrections. The current focused delta passes
18 controls: native session/call unions and distinct identities, progress and
partial snapshots, explicit identity fallback/conflicts, all three validated
pre-prompt terminal codes, mismatched snapshots, and complete service/artifact/
receipt/terminal-readback/seal paths. Normal `MCP_READY` snapshots still record
`promptSubmitted: false` and useful following results still count. No protocol,
native reader, producer, global parser, raw attempt, retry or usage is changed.

Tool counts are unions of native `(session_id, call_id)` with labelled fallback
when either identity component is absent. Phase views are grouped receipt
observations, not native dispatch attribution; the run performs its own union.
Terminal pre-prompt exclusion reuses #275's validator and error contract, not a
search for text or an arbitrary false field. The previous 235-focused/1,694-gate
results do not validate this delta; its new freeze and verification follow.

The P2 metrics cut passed **253 focused tests** and its full gate exited 0:
`passed: true`, `collected: 1712`,
`at: 2026-11-03T08:01:55.101253Z`. Its frozen physical checksum was
`631c341171f237fb300e10c8225d07a82b040e4e3d2d57710d7963fa72c26746`
across 295 files. This gate remains the previous cut's receipt after the next
integration test was added; it is not repeated or presented as a later gate.

The additional cumulative-export control uses the actual `GrokCLIProvider`
adapter with injected runners and blocked sockets, through controller resume,
Service publication, native receipt/trace files, artifact/get read-back and seal
verification. An actual `SEARCH_PLAN_NOT_FOLLOWED` repair resumes the same UUID;
the sealed two-token fixture ceiling stops the next repair. Two cumulative TARs
retain the same WebFetch call ID while their assistant histories/hashes differ.
The previous d939 module reproduces a count of two; current code counts one in
run/member/phase views with two physical attempts/provider calls and all usage,
raw receipts and hashes intact. Completion remains whatever the adapter's
retained status actually observes. The single added test passes, and its
pertinent union/pre-prompt group passes **19 tests**. This is transport-injected
adapter replay, not evidence of real inference, native ordering or v2 capacity
qualification. No production change was needed for this extra control.

Historical snapshot before combined validation: after that control, the host's
23 explicitly staged paths and approved capacity
commit `d791f4f8300eb3ec4561d7a6202158c14ab3c913` were confirmed disjoint.
Native `git cherry-pick --no-commit` applied its eight paths without conflict;
HEAD remains `344b6fcd`. The approved capacity blobs are preserved exactly in
the index. No temporary commit, overwrite, manifest activation or publication
was used. The combined cut is frozen for brief review before its single final
suite; standalone gates 1,700 and 1,712 are retained as prior evidence, not a
claim about the combined tree. The four documentation-only #173 additions on
main remain a later native integration step under maintainer coordination.

Final combined offline validation ran on commit
`ff4225713474b98e32bbd53f2da760f1b7154113`, tree
`8620ad1d636bc2eeb3d25eb459eeda1035bf4800`. All 298 physical code/dependency
hashes still reproduce
`dc37b5bbf5b910571cb180c4b0d5753d7ee00026db6f630bb18d226cc04a3776`.
The single combined gate reports `passed: true`, `collected: 1785`, at
`2026-11-03T08:43:52.198276Z`; the native main merge already incorporated exactly
the four #173 documents without changing code. This subsequent evidence paragraph
is documentary metadata only; that gate remains bound to the validated commit
above, and CI will validate the complete published HEAD. Real-provider acceptance
remains pending: no live inference, calibration, canary or spending was performed.
