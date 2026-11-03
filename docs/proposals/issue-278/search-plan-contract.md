# Sealed search-plan contract

Slices 1–2 implement the request/resolution and discovery behavior described
here. The host phase is implemented in the current offline slice; capacity
migration remains separately owned work. The
current resolution seals declared intent, roster digest and effective member
obligations. Provenance labels (`origin`, `legacy_parent_default`), a separate
request-digest echo in that block are not yet emitted;
request identity remains bound by the existing archive seal/mutation digest.
Host phase/member metrics now persist in the `web_followup` receipt/artifact.

## Public API and canonical form

Add `search_plan` to the request object accepted by MCP, CLI request JSON, and
Python service. Do not add a separate MCP parameter or change `roster.v2`.

```json
{
  "schema_version": "research-request.v1.3",
  "search_plan": {
    "default": "x_first",
    "members": {"primary-docs": "web_first", "public-trail": "parallel"}
  }
}
```

This is a fragment, not a complete research request. The only enum values are
exact lowercase `x_first`, `parallel`, `web_first`; no aliases or truthy coercion.
The object accepts exactly `default` and `members`. Missing `default` becomes
`x_first`; missing `members` becomes `{}`. Omitted `search_plan` on a **new** run
materializes that same object. Reject null, scalar shorthand, unknown keys,
blank/padded member IDs, normalized collisions, invalid values, and IDs absent
from the selected roster (`SEARCH_PLAN_INVALID` / `SEARCH_PLAN_UNKNOWN_MEMBER`).
Validate member IDs after preset/template expansion and roster resolution,
before reservation or provider launch. Overlays are keyed by member ID, never
profile ID, so two members using the same profile may differ.

Seal all new requests as v1.3, carrying the existing v1.2 preset/template fields
as applicable. Add a new JSON schema rather than mutating a historical schema.
Continue accepting v1/v1.1/v1.2 input. Keep historical seals validated against
their own schema/bytes; neither replay nor reprocessing injects a new default.
No change to frozen `shared-research-contract.v1.2.0` is required: request,
receipt, limitations, existing evidence packets, and follow-ups carry the work.

Use existing `canonical_json` (UTF-8, sorted object keys, compact separators)
and archive sealing/idempotency. Always materialize both object keys. Do not
remove explicit member overrides merely because they equal the default; they
are declared intent. Changing a plan or member overlay with the same mutation
idempotency key is a conflict, not an update to an existing run.

At intake retain a host-derived resolution alongside the request, bound through
the archive to request identity and directly to the roster digest. It records
effective member mode, policy/contract exclusions and allowed obligations.
The client cannot submit that resolved output as authoritative input. The
receipt echoes the declared object and resolution, even when no worker ran.

Use `plan_sha256 = sha256(canonical_json({declared, roster_sha256, resolved}))`;
Any later request-digest echo belongs outside that calculation, so no circular
hash is introduced. `resolved` is keyed by member ID and carries
`requested`, `effective` (enum or null), `applicability` (`applies` or
`not_applicable`), `reason`, `allowed_native_tools`, and `plan_required_tools`.
An offline/lot row has `effective: null` and a concrete reason. A conflicting
WEB policy returns a stable error code and message naming the requested mode,
member, unavailable tools and compatible explicit route, before there is a run
receipt. First-turn observations and compliance are
outputs, not part of this immutable intent digest.

## Inheritance and compatibility

- Retry/resume/checkpoint: use the run's sealed resolution, never a current
  global default. Reject a changed request/roster digest as today. Old checkpoints
  without a plan remain `legacy_unspecified`; no new X obligation is retroactive.
- `continue_research`: omission inherits the parent's explicit sealed plan as a
  complete object, before normalizing defaults. A supplied plan replaces it;
  member maps are not deep-merged. With a replacement roster, inherited unknown
  member overlays fail and name the IDs; require an explicit replacement plan.
  Do not silently drop or reassign them. A legacy parent lacking a plan uses
  the new-run default on its new continuation; the parent remains unchanged.
- Presets: existing request-skeleton plan is a default; an explicit caller plan
  replaces it. Existing pinned presets/profiles are not edited in place.
- Templates: preserve/remap the source run's member plan to slot IDs using the
  same established member-to-slot mapping as tool policy. A reduced width only
  selects corresponding slot overrides. New template versions carry this field
  in their content hash; legacy templates remain byte-identical and use a
  visible new-run default if they lack it. Caller overrides use the existing
  template consistency check, with a concrete error instead of being discarded.
- Lens-proposed children inherit the proposing member's resolved plan, unless
  an existing authorized role binding selects another roster member; in that
  case inherit the selected member's overlay. Record the binding. They do not
  count as another declared roster lens.
- Host follow-up and adversarial/synthesis stages have explicit phase semantics;
  they do not inherit a discovery X obligation by accident. They remain bound
  to the original owner/member policy, budget, and evidence.

## Permissions and applicability

A plan orders permitted discovery; it grants no tool. Resolve WEB/ASSIGNED/NONE,
frozen corpus, run allow/deny, then member allow/deny using the current
intersection. Derive applicable obligations only after that intersection.

| Dispatch / policy | Required behavior and visible receipt |
|---|---|
| WEB, X and web permitted | Apply chosen mode. `x_first` requires first native research action XSearch; `parallel` requires XSearch and WebSearch in the first observable assistant research turn. |
| WEB X-led plan, X denied or omitted by an allow list | Reject intake/preflight with `SEARCH_PLAN_TOOL_POLICY_CONFLICT`, requested/effective/reason and the concrete route to set `web_first` explicitly. This also applies when x_first came from the new-run default: no silent downgrade. No provider call, missing-X flag, or tool expansion. |
| WEB parallel, WebSearch denied | Reject the contradictory first-turn obligation; name the denied tool and require an explicit compatible plan/policy. Do not call a single channel parallel. |
| WEB x_first, WebSearch denied but WebFetch permitted | X discovery and direct linked primary fetches are possible. Echo the restricted follow-up surface; missing direct target is an explicit unresolved gap. Never call denied WebSearch. If WebFetch itself is denied, reject the X-led follow-up contract rather than bypass it through host capture. |
| NONE / `retrieval:none` | `not_applicable`, reason `offline_contract`. No discovery tool demand or X retry. The new default does not turn an offline run online. |
| ASSIGNED lot | `not_applicable`, reason `assigned_lot`; WebFetch only assigned URLs/allowed hosts. No X/WebSearch, no off-lot host follow-up. |
| Frozen-corpus NONE | `not_applicable`, reason `frozen_corpus`; no discovery/follow-up calls, no missing-X flag. Preserve corpus hashes. |
| Tool unsupported / capability not proved | Record `capability_unverified` or `unsupported` separately; never label it model omission or expand permissions. A strict acceptance canary fails/blocks on it. |

The start error/response and, for accepted offline/lot runs, receipt and human
limitation must name requested mode, effective applicability, and exact reason.
The operator must not discover an incompatible plan by parsing raw traces.
Denied X is never a `REQUIRED_TOOL_NOT_USED` miss or a reason to expand tools.
Check direct Python controller entrypoints as well as service/MCP: bypassing one
adapter must not bypass these rules.

## Defaults, prompts, and required tools

Keep immutable selected profile bytes and `content_sha256`. The provider gets
an ephemeral method overlay plus the resolved member plan. The request/roster
and plan digest stay in archived intake/receipt data. Name X tools
first for X-led discovery; keep authority instructions intact. Change defaults
only for newly generated built-in/template profiles; preserve explicit
`required_tools`, old versions, and all qualification evidence. Resolve the plan
before selecting generated defaults: X-led defaults advertise XSearch first,
then WebSearch/WebFetch; web_first defaults advertise WebSearch/WebFetch.
Plan obligations are distinct from
profile-required tool notices, especially when an empty search has no URL to fetch.

One resolved value drives the base system prompt, method limits overlay,
initial first-action instruction, empty-end-turn execute-now prompt, seeded
retry, fresh-session retry, and host-rendered fallback text. No prose heuristic
may replace an explicit plan. `web_first` retains web discovery and makes no
new X requirement; X remains available if policy permits later use.

- `x_first`: first research action is a native XSearch variant, then follow kept
  leads on primary web pages. Do not translate `from:`/`min_faves:` X operators
  into a WebSearch obligation. One starter query per call; mission continues.
- `parallel`: both native channels begin in the same first assistant research
  turn, then web follow-up of kept X leads. This means two channel calls in that
  turn, not guaranteed physical simultaneous execution. First-action text and
  retry explicitly require both. A paper-search call cannot satisfy either.
- `web_first`: first native research action is WebSearch (or permitted assigned
  direct web retrieval where applicable); no new requirement to call X.

Observe order/turn IDs from the retained trace, not merely the unordered tool
name set. When the pinned CLI trace cannot establish the first-turn property,
report `order_unobservable` and do not claim `parallel` satisfied. API docs are
not proof the CLI offers this observation. Tool availability and first-turn
observability need an explicit preflight/canary result before capability claims.

Current cut: no inspected native CLI format proves those coordinates. Generic
`sequence` / `assistant_turn_id` keys found by the recursive receipt walk are
untrusted, including keys inside a tool result that reuse real call IDs. The
adapter leaves order unobservable and retains the original raw trace. Synthetic
scripted receipts exercise the comparison logic only; they are not native turn
proof. A future adapter may populate coordinates only from a verified native
envelope/current-turn contract, reusing integrated export metadata where proven.

## Misses, failures, and retries

At the earliest durable result boundary, record each discovery attempt's plan
obligations, actual attempted calls, returned/failed calls, and miss before a
retry. A useful web-only result is retained and may merge; it is not an empty
payload and must not inflate `INITIAL_PHASE_EMPTY` or erase first-attempt usage.
Schedule the missing allowed X/channel work before final synthesis using the
existing incomplete/contract retry path and cap. Introduce a distinct
`SEARCH_PLAN_NOT_FOLLOWED` reason; do not redefine every #270 required-tool miss.

Use #269 same-session/fresh-session/mission preservation and #270 per-member
receipts. Missing-X retry chooses XSearch; parallel retry asks for both channels
even if one ran earlier, so first-turn compliance can be observed on that retry.
All empty/tool-miss retries share the existing member contract-miss allowance
(`EMPTY_LENS_ATTEMPT_CAP = 5`), run budget, cancellation and dispatcher controls. No nested
five-attempt loop is added. Preserve the first attempt's miss even after recovery.

A failed executed XSearch counts as an attempted X call, not a successful search
and not a missing-X omission. Retry only existing retryable execution failures
under the same bounds; unsupported tools do not trigger futile model retries.
Empty successful X results plus an explicit gap are valid research. Exhaustion
uses existing partial-roster/limitations behavior with a separate plan-compliance
flag; useful delivered claims and tool completeness remain separate facts.

## Capacity contract migration

Reuse the already-defined `web-tools.v2` grant exactly:
`{"version":"web-tools.v2","allowed_tools":["WebSearch","WebFetch","XSearch"]}`.
Keep v1 exact and historical. New capacity pack versions declare v2 and have
X-specific workload acceptance (an executed recognized X variant with complete
trace plus web capture), not only generic successful completion.

Make pack validation, capacity invocation, command audit, preflight evidence,
and qualification binding agree on the selected contract/hash. Keep accounting
order separate from search order so legacy receipts retain their rows. Existing
WebSearch/WebFetch help/binary probes remain evidence only for those tools.
Do not append X to `available_tools` because a constant, docs, or permission
list contains it; add X only with retained exact-model/adapter evidence.

Legacy capacity/qualification remains readable and scoped to its original
tool contract. A v1 binding is never evidence that a profile or concurrency is
qualified for X. New stored method defaults require new profile versions/hashes
and empty/reset qualification metadata until independently exercised. An exact
ephemeral plan overlay need not rewrite or requalify every selected method:
record its effective tool-contract identity separately from profile selection.
A web-v2-qualified profile is not runtime X preflight proof; runtime X proof is
not a new profile qualification. Do not
rewrite registry files, normalize everything, auto-calibrate, or change models.
