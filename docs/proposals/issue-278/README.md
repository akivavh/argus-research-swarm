# Issue #278: reviewable implementation proposal

Status, 2026-11-03: the latest native revalidation demonstrates real host recovery
and the corrected evidence-row contract. Both host batches completed over ten
targets, preserving 31 valid native evidence rows and publishing two newly
web-supported targets with unchanged canonical identity. Three access failures
remain, so the stronger frozen auxiliary canary stays false. The six literal
issue criteria are assessed separately: the missing per-member class field is
repaired using the existing publication projection and checked against the real
sealed outputs without another provider. PR #301 remains draft for maintainer
review. See [native revalidation and literal scope](native-revalidation-and-scope-2026-11-03.md)
and the unchanged [earlier negative evidence](native-case-2026-11-03.md).

**End condition for the future implementation:** a new run seals a search plan
per run/member, follows it in discovery and bounded retries, follows eligible
X-only claims on the web before synthesis, and reports the original attempts,
retained evidence, outcomes, and costs truthfully at member and run level.

Recommend extending the existing request, provider invocation, and controller
phases. Reuse the native batched verification phase pattern, grouped per member,
to attach second evidence packets to the same claims; do not introduce another
orchestrator or replace the provider adapter.
Keep `x_first` as the established requested default. This work includes no
search-order experiment or new calibration. Historical figures in #278 do not
establish controlled improvement.

The counterargument remains material: #278 reports that web-only retained more
claims on one #90 question, and X-led work often stopped without web support.
Those reports support testing the complete follow-up path and its cost; they
do not establish that an X-led default is universally better. `web_first`
remains an explicit choice for questions without a public trail.

The existing batch scheduler/checkpoint path can be reused. Its actual gap is
the merge contract: verifier verdicts do not append exact packets, and ordinary
multi-claim output is reidentified per attempt. Add a narrow host-whitelisted
target binding for the existing claim/evidence output, preserving all target
instances. Prefer one batch per member, split only at an actual prompt/closure
limit. One call per claim is a fallback alternative, not the selected route.
A verifier verdict or an HTTP fetch alone is insufficient evidence.

## Read in this order

1. [Current mechanisms and external alternatives](evidence-and-alternatives.md).
2. [API, inheritance, permissions, and provider behavior](search-plan-contract.md).
3. [Host web follow-up and accounting](host-followup.md).
4. [Files and tests to change, red first](implementation-and-tests.md).
5. [Future acceptance and comparable canaries](acceptance-and-canary.md).
6. [Native case, empty-host regression and validation](native-case-2026-11-03.md).

## Scope and evidence limits

- #268, #269, #270, #277 are integrated dependencies according to the parent
  task; their current code and tests were inspected. They are reused, not
  re-opened here. #266 supplies canonical evidence/ancestry prompt closure.
- #275 published cuts `62dfdee1` and `913617fb` are integrated locally and
  reviewed. No manifest, binary or separate worktree was activated. Host work
  reuses the same budget, cancellation, dispatcher and infrastructure-retry
  ledger. No generic admission or budget layer is added.
- The repository indexes are `docs/operating-model.md` and
  `docs/TROUBLESHOOTING.md`. No ADR index or ADR-0028 file was found in the
  inspected tracked Markdown inventory. An obsolete code comment is not a
  decision record.
- Source and validator findings here are direct static observations. External
  documentation and maintained repositories are orientation, not retained swarm
  evidence under repository R5. The proposal does not assert improved research
  quality or that a new native capability has been proven.
- Existing sealed runs, qualification bindings, hashes, and historical counters
  are immutable. The 92 `x_verified_web`, 811 `only_x`, and 1,228 claims in #278
  describe historical material/configuration, not a controlled improvement bar.
- Design-law material stays paused. No new research run, paid purchase,
  autonomous campaign loop, GUI, or new provider/model is proposed for this task.

## Bounds for the future host phase

The host pass is enabled by an applicable X-led plan even when `branch_budget`
is `0/0/0`; that field controls worker-proposed branches, not the host phase.
No value is raised silently. Every target enters the pass. Only a real sealed
budget, current dispatcher controls, cancellation, or irreducible prompt limit can prevent
execution; an arbitrary claim prefix is not a substitute for the complete pass.

When a real sealed budget stops the pass, reuse the current budget-halt and
partial-publication contract exactly. Preserve evidence, cause, and the state
that existing control code assigns, plus `skipped_budget` by claim/member.
The feature must not invent `COMPLETED` or a new terminal state, raise a ceiling,
or add another owner question where the existing contract already settles it.
Partial coverage leaves this auxiliary complete-coverage canary false. The
literal issue's Done when items require a web pass and reported verified count,
not successful resolution of every target. The two assessments remain separate;
the frozen canary result and its original checks are never rewritten.

The approved slices stop before this host phase. If its later implementation
reveals an actual incompatibility with the existing halt contract, name the
exact code/schema conflict before choosing another behavior.

## Review acceptance for this proposal

- Every requested behavior has a named current integration point and a planned
  failing test; every new mechanism has a concrete current gap.
- Offline/lot exclusions are visible and never become missing-X failures;
  contradictory WEB plans/policies are rejected before provider execution.
- Follow-up preserves X and web packets and the canonical claim identity.
- Raw attempts and first-attempt counters survive successful retries.
- Live work has a frozen comparison, explicit marginal benefit/cost and fresh
  native billing `creditUsagePercent` plus period, with an 80% usage ceiling.
  Token reservations have separate units and cannot establish credit headroom.
  No implied permission to launch.

Validation of the proposal and partial cut is recorded in
[implementation-and-tests.md](implementation-and-tests.md#proposal-validation).
