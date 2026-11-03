# Host-driven web follow-up

## Phase and target manifest

The host already creates follow-up obligations through
`apply_only_x_claim_followup`; add execution inside `ResearchController` before
optional adversarial verification and before synthesis/publication. For PANEL
this means before final contract synthesis; do not invent an extra PANEL
model-synthesis stage. For BATCHES the declared lot grant stays ASSIGNED/NONE,
so X-led host discovery is not applicable and the synthesis worker remains NONE.

Order: finish permitted discovery and plan-miss retries, finish already
authorized proposal waves, normalize source lineage/classification, freeze the
follow-up target manifest, drain its admitted work, then optional adversarial
verification and existing synthesis/finalization. Use the same order after
checkpoint recovery; a later phase cannot run while admitted follow-up work is
runnable. No rescanning loop adds targets from follow-up discoveries.

Manifest selection is host-owned, deterministic, and bound to the plan/roster:

1. Select existing claims with current `verification_class == only_x` whose
   owning discovery member resolved to X-led (`x_first` or `parallel`) and whose
   dispatch allows web follow-up. Use current #277 origin classification.
2. Reuse the only-X follow-up object/IDs. Exclude a claim already refuted by a
   qualifying contradicting packet whose **own origin is web**, as #119 does.
   A web ancestor of an X/local packet does not satisfy that condition.
3. Record every eligible target, not only those selected for dispatch. Sort by
   stable owner member ID, proposition ID (where present), then claim ID.
   Record already-settled, policy, and contract exclusions separately.
4. Store claim ID/text hash, proposition ID, owner member/branch, existing
   follow-up ID, evidence/source IDs, plan digest, and state before spending.
   Crash/recovery uses this same manifest, not a newly ordered ledger.

## Reuse native batching before adding calls

Use one host batch per owning member, preserving every eligible target claim
instance and its exact text. Reuse the existing adversarial phase's batched
branch scheduling, durable attempt boundaries, and snapshots, with a distinct
`web_followup` purpose. Its `sample_propositions`/`max_claims` filter is not used:
the whole eligible manifest is the pass. Optional adversarial verification
remains separate and keeps its own configured sampling semantics.

Per-run batching was considered: it can mix different member allow/deny policies,
method pins, and ownership. A union would widen authority; an intersection can
unnecessarily disable a member's authorized route. Per-member batches preserve
these boundaries directly. A future merge of homogeneous batches needs evidence
of a benefit; it is not required now. A new call per claim is not selected.

The concrete native gap is not batching capacity: `_scope_attempt_ids` normally
namespaces every output claim to the attempt, except one rooted adjudication;
`verification_results` only emits verdict/source IDs. Add a narrowly scoped
host-owned `target_claim_ids`/text-hash manifest to the invocation and merge path
for this phase. Each worker evidence row has a unique local `claim_id` and uses
`parent_claim_id` for the exact canonical target ID, with byte-identical target
text. Several rows can then append distinct packets to the same target without
violating worker-output uniqueness. Bind only within this member's frozen batch,
with matching frozen/current text and canonical owner; preserve the canonical
claim's existing parent instead of introducing a self-parent. A single exact row
on the canonical ID remains compatible. The native worker protocol still rejects
duplicate IDs inside one output with `WORKER_DUPLICATE_ID`. No row, quote or
conflicting relation is selected away or coalesced by this binding.
Changed assertions become new children of the target.
Do not make arbitrary known IDs globally reusable or change ordinary discovery.

Pack all targets of a member first. Split deterministically only when the real
prompt/closure byte limit demonstrates the batch does not fit. Reuse #266 closure
and fitter; no arbitrary claims-per-call threshold or fixed prefix. Each chunk
retains every target's evidence and ancestry. Record target-to-chunk mapping,
actual size/limit, and why a split was necessary. A single irreducible closure
that cannot fit remains an explicit gap without a provider call.

Use deterministic branch identity from `(run_id, phase, member_id, chunk_digest)`.
Snapshot/capability inherit the exact owning member pin. Record the phase and
owner/member binding separately from user `branch_proposals`. Host follow-up is
enabled by the applicable sealed X-led plan even with `branch_budget: 0/0/0`,
just as optional host verification is not a worker proposal. Do not raise the
proposal budget or require it to activate #278. These batches are not extra
roster members, but consume the shared run/campaign budget and active-worker cap.

## Web-only invocation, not extra permission

The follow-up phase applies a `web_first` execution overlay to the exact pinned
method and includes a concrete primary-web verification mission. Its native
tools are the intersection of the owner's WEB grant and run/member policy,
further narrowed to WebSearch/WebFetch. X is withheld for this phase; no
missing-X check applies to follow-up/verifier/synthesis attempts.

An allowed direct WebFetch target can be tried without WebSearch. The host
cannot use `host_fetch` as a back door when WebFetch was denied. `host_fetch`
retains origin bytes for a permitted discovered URL; it does not discover a
source or establish semantic support. Paper search, if already authorized,
keeps its current legal-OA restrictions and does not magically make a web claim.

Prompt the batch's whitelisted target claims and necessary context. Reuse #266
`known_evidence` and `_close_prompt_ledger` for canonical support, peer-deduplicated sources,
claim-parent ancestry, and every source `parent_source_id`, `discovered_via`,
and `version_of_source_id` ancestor. Add the host follow-up phase as a scope
trigger; do not fake `proposed_by` merely to activate existing projection.
The fitter must preserve that closure, including original X/mirror lineage.
If irreducible support is too large, record `prompt_budget_exceeded` before
provider execution; never trim away the evidence needed to judge the claim.

The worker must return exact target IDs/text, web sources and exact quotes with
relation `supports`, `contradicts`, or an explicit unresolved gap for each target.
It cannot declare itself verified. The phase-specific mapping retains the
existing rule that a changed assertion is a child finding and does not settle
the target. Do not rewrite the original text to make the new source fit.
New discoveries do not launch another
follow-up wave within this pass.
Exclude this phase from worker-proposal expansion and required-X scheduling;
record any ignored proposal with `host_followup_phase` as the reason. Otherwise
the generic post-wave proposal hook could accidentally turn one pass into new
discovery work. New supported child findings remain retained evidence, not
authorization for another wave.

## Merge and epistemic outcomes

Reuse normal source registration/deduplication, retained artifact capture,
exact-citation verification, `_merge_claims`, packet eligibility, proposition
identity, counterevidence linking, and `append_ledger_revision`. Append new
packets; keep the original X packet, source, discovery link, and claim owner.
Do not replace X with web or count a renamed/new child as target verification.
Existing frozen compiler/source-closure validators remain authoritative.

The implemented, host-only dedup exception preserves distinct X/web-primary
source identities when canonical bytes coincide. It requires the web source's
own trace-verified HTTP retrieval bound to its declared URL. Equal hashes may
share storage; they do not establish independent corroboration. X source and
packet authority/scope remain unchanged. Same-origin/mirror aliasing remains;
the host cannot promote an aliased X node into decision material. Normal native
primary-world authority, raw-byte provenance and exact-quote eligibility apply
before a host packet can support or refute the target.

The original proposal assumed a stable proposition ID. That assumption was
corrected after a red test: #125 intentionally includes evidence scopes in its
native identity. A new world-scoped packet can change it. The stable target is
claim ID, exact text, owner and original evidence; the manifest preserves
`original_proposition_id`, checkpoints expose `latest_proposition_id`, and final
publication records the actual research-record `final_proposition_id` with an
`evidence_scope_expanded` transition. No hash/group/relink algorithm is changed,
and an intermediate ID is never labelled final.

| Observed result | Required state and counting |
|---|---|
| Retrieved, exact-cited supporting web packet on the target | Recompute `x_verified_web` with `claim_evidence_profile`; preserve both packets. A decisive adopt additionally needs existing material/authority eligibility and a non-conflicting ledger result. Classification alone is not permission to decide. |
| Qualifying contradicting web packet | Preserve contradiction; existing ledger rules decide reject/unknown/conflict. Report `refuted_web`, not verified support. The classification may remain `only_x`; a separate refutation count is necessary. |
| Both decisive support and contradiction | Preserve both, counterevidence links and `unknown`/`followup_required` disposition. Report `conflicting`, never an unqualified success. |
| Retrieved page, no exact quote / wrong text / non-material source | Preserve source/coverage and the honest gap; no supporting verification count. |
| Search finds no suitable primary web source | `no_qualifying_web`; leave target follow-up requested. Executed search plus a gap is valid; do not retry as empty merely to manufacture support. |
| Worker omits a target from the batch output | `target_omitted`; preserve that target's original follow-up/evidence and report missing coverage. A returned batch is not evidence that every target was considered. |
| Fetch failed / unsupported media / blocked access | Keep failed coverage and exact error; no retrieved/cited packet is invented. `access_failed` is distinct from unsupported X or missing-X behavior. |
| Provider cannot use required capability | `access_failed` with the original typed capability error; preserve trace/error, no downgrade to another model and no invented tool call. |
| Budget, cancellation, or closure prevents dispatch | `skipped_budget`, `cancelled`, or `prompt_budget_exceeded` by target/member. Remains unresolved, not sampled and failed or refuted. |

Close/settle an internal follow-up object only after the host sees eligible new
evidence and recomputes the target ledger, using the schema's existing follow-up
state vocabulary. Mere model verdict, source existence, or classification
string is insufficient. Host operational outcomes belong in telemetry/receipt,
not new invented frozen-contract states. For unresolved targets preserve an
explicit follow-up object, exact gap, and limitations through subset publication.

## Shared bounds and recovery

This pass uses existing provider invocations, archive receipts, checkpoint and
cancel control. It is a finite manifest, not an autonomous run/campaign loop.
Admit the packed member batches/chunks through the shared active-worker limit;
do not fan out one worker per claim. Actual global parallelism belongs to that
shared path, not a private concurrency setting in this phase.

The integrated #275 ledger supplies the existing infrastructure allowance;
host chunks cannot mint another slot after their member/owner used it. Reuse
existing sealed-run cutoff, campaign reserver, cancellation and dispatcher
controls. Host cost is currently unmeasured: the estimator exposes its known
discovery/shared-retry component separately and leaves the complete projection
null. Campaign/cell admission rejects that incomplete projection before reserve
or dispatch. There is no numerical host fallback, second ledger, admission
layer or percentage-to-token conversion. Missing usage (`USAGE_UNOBSERVED`),
budget exhaustion, or operator cancellation stops new dispatch immediately.
An estimate is not a hard maximum: preserve any in-flight overshoot and report
that limitation; never promise an exact upper bound the provider cannot enforce.

Each target enters one semantic batch/chunk in this pass. Only existing
transport/structured-output recovery may retry under its existing caps and
shared reservation accounting; it does not resample a claim until supported.
Discovery empty/tool-miss retries keep the single existing member cap of 5.
Do not add a new five-attempt loop per target or reset a cap for a new phase.

Every eligible target belongs to the complete pass; there is no arbitrary
prefix or fixed target cap. Reserve batches only while the real sealed ceiling
permits them. If that ceiling stops dispatch, mark the affected complete chunks
`skipped_budget` with their reservation/remaining-budget evidence and preserve
unresolved obligations through the existing budget-halt/partial-publication
contract. Keep its cause and actual state; this feature does not assign a new
`COMPLETED` or add a new owner-input lifecycle. Current control code is the
authority (`controller.py:1311-1335,1400-1417,1470-1488,2330-2437`).
It cannot pass full-coverage canary acceptance by excluding difficult targets.

Reuse PLANNED-before-invoke and RUNNING-before-call checkpoint semantics.
After merge, persist each target outcome and evidence IDs before marking the
batch complete. Resume an uninvoked PLANNED batch safely; reconcile a RUNNING
batch's retained trace/output or block ambiguity. Repeating resume/finalize must not duplicate
calls, packets, evidence counts, branch IDs, reservations, or target outcomes.

## Receipts and member attribution

Add `search_plan` (declared + resolved) and `web_followup` blocks to the receipt.
The latter includes the frozen target manifest identity, before/after claim
classes, selected/executed/settled/remaining target IDs, outcome counts,
reservations/observed usage, skipped reasons, and original owner member.
Use `coverage: complete|partial|not_applicable`; `complete` means every eligible
target has been addressed with an observed terminal response, not that all were
supported. Omission, access failure, budget/cancel or irreducible closure leaves
coverage partial. `executed_target_ids` requires retained provider observation;
a merely PLANNED attempt is not execution. A validated terminal native
pre-prompt error also excludes that attempt: it proves the prompt was not
submitted. An ordinary `MCP_READY` snapshot with `promptSubmitted: false` is
only the readiness snapshot before submission and does not exclude a later
observed result. Attempted IDs, raw receipts, usage and provider calls remain
visible. Other backend dispatch/order remains unknown.
Each target row stores all claim-instance IDs, original/new evidence IDs,
member ID, chunk/attempt IDs, outcome, and whether it survived publication.
Do not collapse instances into one representative and lose the other packets.

For each declared member and the run, report:

- All attempted XSearch/WebSearch/WebFetch calls, returned/failed observations,
  first-attempt calls, first-attempt compliance, retry counts, final compliance,
  and discovery/follow-up/adversarial phase counts. Preserve unobservable values
  as unknown; do not infer execution success from the name alone.
- Retained X sources using #277 origins, and published claim classes
  `only_x`, `x_verified_web`, `only_web`, plus unclassified and refuted/conflicting
  outcomes. Keep discovery origin separate from verification class.
- Before-follow-up ledger counters and final published-subset counters with
  explicit basis. A subset that drops a target is `omitted_from_publication`,
  not a verification or an erased attempted follow-up.

Raw trace/stdout, tool receipts, provider receipts, initial misses, stop reasons,
and usage for failed/retried attempts remain immutable. Add derived views;
do not overwrite `initial_phase_empty_by_profile_id` or make `attempts_by_stop_reason`
describe only the last successful attempt. Original source dedup and aliases
must remain reconstructible.

Run unique sources/claims are set unions. Member counts may overlap through
`discovered_by`, canonical support, or shared propositions; they are not summed
to produce run unique counts. Explicitly use owner membership for claims and
`discovered_by` for source discovery; keep follow-up work attributed to its
original owner. Do not equate discovered-by with supported-by. Derive counters
from retained calls/packets and the published contract, never worker summaries.

Native tool counts independently union `(session_id, call_id)` in each receipt
set; repeated full-session exports do not create new calls. Missing native
identity uses an explicitly labelled attempt/index fallback. Progress from
observed to completed updates that one call. Conflicting tool/argument/result
identities remain visible as unverified rather than inventing completion; an
ambiguous tool name is unclassified. Provider calls, physical attempts and token
usage remain separate counts. Phase/member tool views describe observations in
their grouped receipts, not proven native dispatch in that phase. A call can
appear in multiple phase views while the run union contains it once; phase or
member totals must not be summed to obtain the run count. No native time-window
auditor or trace producer is changed by this projection.
