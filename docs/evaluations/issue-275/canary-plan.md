# Issue #275 — proposed 20-lens service validation

Execution update, 2026-11-03: the single 20-lens service test has now
completed. [Live result and limitations](live-canary-2026-11-03/README.md) record
the bindings, native over-estimate acknowledgement, unchanged 20M cutoff,
all receipts and the valid seal. The
original proposal below is preserved as the pre-execution plan; its admission
block was superseded for this one execution by the recorded admission change.

Original proposal status: no live template/profile registration, operator manifest,
run creation, launch or provider call has occurred for this plan. Isolated
application, compilation and tests were already authorized. The final adapter
gate passed and independent re-review addressed all three findings. The later
[retry-retention follow-up](mcp-retry-retention/change.md) also passed its gate
with 1,559 collected tests and supervising review. Live
execution remains blocked by weekly-spending protection and outstanding real
service acceptance; this publication does not request the isolated authorization
again.

The acceptance target is the behavior in [issue #275](https://github.com/akivavh/argus-research-swarm/issues/275):
first and resumed prompts wait for their own session's MCP readiness; a bounded
failure has its own infrastructure outcome; a verified reconnect-related empty
turn preserves the ordinary empty ladder and retries the full task once.
The generated research report cannot establish those runtime facts.

## Concrete request and roster

[canary-20-lens.proposed.json](canary-20-lens.proposed.json) contains the normalized
request, all twenty member snapshots and pins, the roster and its source template.
Canonical LF SHA-256:
`f02f435bfb02d25b79d76cb9112e9be8d55bbc2f9b7bc4fac04908af2347fe48`.
The service consistency record retains the original Windows-byte digest;
[artifact-digests.json](artifact-digests.json) binds both representations and
the unchanged canonical request/roster identities.

Question: “For Argus issue #275, which maintained native ACP/MCP mechanisms
support waiting for same-session MCP readiness before the first prompt and
resume, and safely attributing/recovering an empty turn after a reconnect?
Retain primary evidence and explicit counterexamples.”

Each lens retrieves one or two directly relevant primary pages, retains a finding
or an explicit gap, then stops. The plan does not use paused design-law material.
It reuses only capability/tool methods and budgets from the issue's sealed
40-member reference through the existing roster-template implementation.
The twenty foci are:

1. Same-session readiness on `session/new`.
2. Same UUID and readiness on `session/load`.
3. Resolved initialization and enabled/disabled/unclaimed servers.
4. Finite deadline and distinct pre-prompt timeout.
5. Auth-required and unavailable servers.
6. Malformed status and unknown readiness.
7. Cached native list RPC, deadline and observer identity.
8. Prompt UUID, turn coordinates and typed UTC clocks.
9. Post-ready disconnect/restart and connecting reminder.
10. Native role/event/hash proof versus quoted content.
11. Physical attempt receipt and zero-tool attribution.
12. Shared infrastructure allowance versus ordinary empty ladder.
13. Checkpoint, full-task resume and immutable policy home.
14. Actual/unknown usage and budget cutoff.
15. WEB tool fencing.
16. ASSIGNED source/domain fencing.
17. NONE tool policy.
18. Detached worker executable/manifest/pin identity.
19. JSON/schema and exact `grok-4.6` → `grok-4.6-build` mapping.
20. Cleanup, reconciliation and complete native history spans.

The native template selects 18 DISCOVERY and 2 SOURCE_TRACE seats, with native
member IDs `slot-01` through `slot-18`, `slot-35`, `slot-36`. The selecting client
is CODEX/codex. This is a 20-seat PANEL; all branch-expansion axes are zero.

The first helper-only proposal was preserved separately. The current proposal
was then produced through the real `ResearchService.expand_template` →
`ClientCatalog.create_profile` → `_start_roster` → `verify_roster_profile_pins`
path in a temporary validation catalog. All twenty foci and stored profile pins
matched, the request retained the 20M-token budget, and the catalog had zero
runs and zero launches. Twenty fixture profiles were created only inside that
temporary catalog; no live catalog was changed.
[Consistency result](canary-service-consistency.json), roster SHA-256:
`624d7ad09cf3f54643b0a34693cf6944e3d2dcc05cf2a197a23d3442f589e306`.

## Estimated tokens and independent credit ceiling

[canary-usage-proposal.json](canary-usage-proposal.json) retains the estimate and
source digests. The existing native estimator used one catalog-anchored, sealed
reference from issue #275: 40 lenses, 69 metered provider receipts, 36,573,446
tokens. It projects **19,201,056 tokens** for twenty seats, including its existing
914,336-token retry allowance. The proposed explicit request cutoff is
**20,000,000 tokens**, with `acknowledge_over_estimate=false`.

This is an uncertain planning estimate from another question/engine/configuration,
not a controlled cost prediction or a spending target. The token cutoff stops
subsequent dispatch; already-running calls can overshoot it. No conversion to
money or weekly-credit percentage has been established.

The latest supervising native billing observation was 49.0% of the WEEKLY
period at 2026-11-03T01:40:55.062486Z, for the period from
2026-10-28T20:37:48.286Z to 2026-11-04T20:37:48.286Z. It is dated evidence,
not a current balance guarantee. A fresh reading would still be only an
observation. The reviewed native
surface offers `creditUsagePercent` and `currentPeriod`, without an established
reservation or maximum backend charge per call. **49% does not reserve 31
percentage points** below the independent **80% total-weekly ceiling**.

The 20M-token cutoff is checked after receipts while calls may already be active;
local process cancellation does not bound charges on the backend. No token-to-
credit conversion or arbitrary margin establishes admission. Live execution and
calibration therefore remain blocked, rather than waiting on another quota
reading or a repeat permission question. No new quota investigation, provider
call or purchase is part of this publication.

The pinned `handle_get_billing` deserializes a typed `BillingConfigResponse`
without `flatten`
([source](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/extensions/billing.rs#L182)).
We do not infer global absence of backend fields or controls; the required
spending control has not been established on the reviewed surfaces.

## Execution boundary and evidence

Use the real service and detached-worker path with the accepted operator-only
manifest. A direct controller run is partial evidence. Bind the code revision,
normalized request/roster hashes, manifest path/digest and exact candidate bytes
before launch, and retain the worker's matching identity. The immutable native
candidate is `1.0.45 (c845c64290aa)`, SHA-256
`f1a1d9273cb0cec2a4397f62917325e8718554dedf467906e6b1fbb8cee5e278`.
The installed/default 1.0.46 pin remains unchanged.

For every physical attempt, including resumes and failures, retain:

- Branch/attempt/session/prompt identities, the native readiness snapshot and
  first-prompt/turn coordinates. Its snapshot is a pre-prompt observation, not
  a guarantee of continuous server availability.
- Exact native history, event and export-metadata members and hashes; audit every
  current-turn span for the connecting reminder, including failed/empty turns.
- Tool receipts, actual usage or explicit unknown, the first failed receipt and
  terminal evidence. Completed model calls with full receipts expose all eleven
  captured-input/trace/receipt artifacts through public read-back and a valid seal;
  pre-prompt or interrupted captures state their partial/unknown evidence honestly.
- Full-task same-UUID infrastructure retry, its shared allowance and unchanged
  ordinary empty-ladder counters, request/method/focus/seeds/tool policy/budgets.
- Actual alias/backend mapping, native allowed-tool policy and cleanup state.

Acceptance requires at least twenty declared lenses and **zero attempts** whose
native current-turn history contains the connecting reminder. An ordinary empty
attempt is not itself a barrier failure. If a reminder occurs, preserve it and
the bounded recovery evidence; do not claim the replication criterion passed.
Twenty clean lenses also cannot replace the separate injected ready/restart,
spoofing and retry-budget controls already exercised offline.

Stop further dispatch on unknown readiness/history, binding or binary drift,
unknown usage, exhausted budget or missing failed-call evidence. None of these
local controls establishes the missing weekly backend-charge bound. Retain
evidence and use the existing lifecycle controls;
do not relaunch automatically. A current-query comparison is needed before
claiming a change in empty-output rates; the old issue counts are not that control.

Rollback removes the operator opt-in and uses the installed default for new
runs. Existing candidate runs remain bound and cannot silently resume on another
executable. Their terminal archives remain readable after candidate removal.
